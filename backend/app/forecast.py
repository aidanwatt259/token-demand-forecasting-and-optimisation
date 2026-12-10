"""Hourly token-demand forecaster - production port of the team's Step_4_Final_Models.ipynb.

Pipeline (same steps and settings as the notebook's Part 3 winners)
    1. Aggregate the raw BurstGPT request logs in Neon to one hourly table per LLM on
       the trace's true clock: tokens, requests, failures, response/API tokens, the
       biggest request and the tokens in each 5-minute slice of the hour. Days no file
       covers are missing (not zero), and days copied from the week before are removed.
    2. Build the notebook's 48 features. Every one uses data up to the end of the
       previous hour only.
    3. Fit the tuned winner for the workload on a detrended target (the change from the
       previous hour, divided by the recent traffic level):
         GPT-3.5 -> LightGBM, also deseasonalized (option C)
         GPT-4   -> Hist Gradient Boosting (option B)
    4. Forecast one hour ahead, hour by hour, retraining every 24 hours, exactly like the
       notebook's running forecast. The dashboard's 24 hours are the last day of the trace.
    5. Backtest: the notebook's 28 test days, scored with MASE and MSSE against
       "the next hour equals the previous hour" (below 1 beats it).
    6. Convert to OUTPUT tokens/sec with the workload's measured Response/Total token
       share, and write the forecast + run metadata to Neon, tagged by workload.

Neon holds trace files 1 and 3 (file 2 was never loaded), so training has fewer
hours than the notebook. Test MASE: GPT-3.5 0.778 (notebook 0.764), GPT-4 0.883
(notebook 0.875).

Run from /backend:
    .venv/bin/python -m app.forecast                   # both workloads, write to Neon
    .venv/bin/python -m app.forecast --dry-run         # backtest + print, no write
    .venv/bin/python -m app.forecast --workload gpt4   # one workload only
"""

from __future__ import annotations

import argparse
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.ensemble import HistGradientBoostingRegressor
from sqlalchemy import text

from .db import get_engine, query_df
from .hardware import WORKLOADS

log = logging.getLogger(__name__)

# Neon tables holding the raw BurstGPT logs (names as created in the Neon project).
SOURCE_TABLES = ["historical_tokens(ds1and2)", "historical_tokens(ds3)"]
SHARE_TABLE = "historical_tokens(ds3)"  # output-token share is measured on the recent file
FORECAST_TABLE = "token_demand_forecast"
RUNS_TABLE = "forecast_runs"

SYNTHETIC_BASE = pd.Timestamp("2023-11-01")  # BurstGPT time zero -> real dates
SEED = 42
RETRAIN_EVERY = 24
BINS = [f"bin{b}" for b in range(12)]


def _lightgbm() -> lgb.LGBMRegressor:
    # Notebook tuned_base["LightGBM"] with the best ChatGPT-3.5 settings from its section 3.4.
    return lgb.LGBMRegressor(
        objective="l1", n_estimators=150, learning_rate=0.03, num_leaves=15, min_child_samples=40,
        subsample=0.8, subsample_freq=1, colsample_bytree=0.6, reg_lambda=20, random_state=SEED, verbose=-1,
    )


def _hist_gb() -> HistGradientBoostingRegressor:
    # Notebook tuned_base["Hist Gradient Boosting"] with the best GPT-4 settings from its section 3.4.
    return HistGradientBoostingRegressor(
        loss="absolute_error", max_iter=250, learning_rate=0.04, max_leaf_nodes=31, min_samples_leaf=20,
        max_features=0.3, l2_regularization=0, early_stopping=False, random_state=SEED,
    )


# Per workload: the model that ranked first on test MASE in the notebook, its target option and weight power.
MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    "gpt35": {"name": "LightGBM", "make": _lightgbm, "target": "C", "power": 0.0},
    "gpt4": {"name": "Hist Gradient Boosting", "make": _hist_gb, "target": "B", "power": 0.0},
}
TARGET_LABEL = {"A": "log level", "B": "detrended", "C": "detrended + deseasonalized"}


class ForecastConfig:
    def __init__(self, workload: str = "gpt35", horizon: int = 24, backtest_days: int = 28):
        if horizon % RETRAIN_EVERY:
            raise ValueError("horizon must be a whole number of days (multiple of 24 hours)")
        self.workload, self.horizon, self.backtest_days = workload, horizon, backtest_days

    @property
    def model_filter(self) -> str:
        return WORKLOADS[self.workload]["model_filter"]

    def as_dict(self) -> Dict[str, Any]:
        return {"workload": self.workload, "horizon": self.horizon, "backtest_days": self.backtest_days}


# --------------------------------------------------------------------------- data

_AGG_SQL = """
    SELECT floor("Timestamp" / 3600)::bigint AS hour,
           floor(("Timestamp" - floor("Timestamp" / 3600) * 3600) / 300)::int AS bin5,
           "Model" AS model,
           sum("Total tokens")::float8 AS tokens,
           count(*)::float8 AS requests,
           sum(CASE WHEN "Response tokens" > 0 THEN 1 ELSE 0 END)::float8 AS ok_requests,
           sum("Response tokens")::float8 AS resp_tokens,
           max("Total tokens")::float8 AS max_request,
           sum(CASE WHEN "Log Type" = 'API log' THEN "Total tokens" ELSE 0 END)::float8 AS api_tokens
    FROM "{table}" GROUP BY 1, 2, 3
"""


def load_hourly() -> Dict[str, pd.DataFrame]:
    """One hourly table per Neon model name ("ChatGPT", "GPT-4"), as in the notebook's Part 1."""
    agg = pd.concat([query_df(_AGG_SQL.format(table=t)) for t in SOURCE_TABLES], ignore_index=True)
    agg = agg.groupby(["model", "hour", "bin5"], as_index=False).agg(
        tokens=("tokens", "sum"), requests=("requests", "sum"), ok_requests=("ok_requests", "sum"),
        resp_tokens=("resp_tokens", "sum"), max_request=("max_request", "max"), api_tokens=("api_tokens", "sum"))
    n_hours = int(agg.hour.max() // 24 + 1) * 24
    covered = np.isin(np.arange(n_hours) // 24, (agg.hour // 24).unique())  # any request that day, any model

    hourly: Dict[str, pd.DataFrame] = {}
    for wl in WORKLOADS:
        name = WORKLOADS[wl]["model_filter"]
        d = agg[agg.model == name]
        g = d.groupby("hour")
        out = pd.DataFrame(index=pd.RangeIndex(n_hours, name="hour"))
        for c in ("tokens", "requests", "ok_requests", "resp_tokens", "api_tokens"):
            out[c] = g[c].sum()
        out["max_request"] = g.max_request.max()
        bins = d.pivot_table(index="hour", columns="bin5", values="tokens", aggfunc="sum").reindex(columns=range(12))
        out[BINS] = bins.reindex(out.index).to_numpy()
        out = out.fillna(0.0)  # no requests in an hour = zero demand
        out.loc[~covered] = np.nan  # days no file covers are missing, not zero
        hourly[name] = out

    # Remove days that are near-copies of one of the 14 days before them (notebook "Remove copied days").
    both = np.hstack([hourly[WORKLOADS[wl]["model_filter"]].tokens.to_numpy().reshape(-1, 24) for wl in WORKLOADS])
    copies = []
    for day in range(1, len(both)):
        for lag in range(1, min(14, day) + 1):
            same = (both[day] == both[day - lag]) & (both[day] > 0)
            if same.mean() >= 0.75:
                copies.append(day)
                break
    if copies:
        log.info("Removing copied days %s", copies)
        drop = np.isin(np.arange(n_hours) // 24, copies)
        for h in hourly.values():
            h.loc[drop] = np.nan
    log.info("Hourly tables: %d hours, %d covered days", n_hours, int(covered.sum() // 24 - len(copies)))
    return hourly


def output_token_share(cfg: ForecastConfig) -> float:
    """Share of tokens that are generated (Response) tokens for this workload.

    Serving capacity is quoted in output tokens/sec, so the total-token forecast
    is converted with this measured ratio.
    """
    df = query_df(
        f'''SELECT sum("Response tokens")::float8 / NULLIF(sum("Total tokens"), 0) AS share
            FROM "{SHARE_TABLE}" WHERE "Model" = :model''',
        {"model": cfg.model_filter},
    )
    return float(df.share[0])


# ----------------------------------------------------------------------- features


class Features:
    """The notebook's simple + full features, scale, usual level and targets for one LLM."""

    def __init__(self, hourly: Dict[str, pd.DataFrame], name: str):
        self.name = name
        self.other = next(k for k in hourly if k != name)
        self.h, self.q = hourly[name], hourly[self.other].shift(1)
        self.y = self.h.tokens
        self.simple = self._simple()
        self.scale = self._scale()
        self.X = self._full()
        self.season = ((self._usual(0) - self._usual(1)) / self.scale).clip(-1, 1).fillna(0)
        self.usable = self.y.notna() & self.y.shift(1).notna() & self.simple["mean_24h"].notna()

    def _simple(self) -> pd.DataFrame:
        y = self.y
        past = np.log1p(y.shift(1))  # everything below starts at the previous hour
        f = pd.DataFrame(index=y.index)
        for k in (1, 2, 3, 24, 168):
            f[f"lag_{k}h"] = np.log1p(y.shift(k))
        f["mean_3h"] = past.rolling(3, min_periods=1).mean()
        f["mean_24h"] = past.rolling(24, min_periods=12).mean()
        hour, day = f.index % 24, (f.index // 24) % 7
        f["hour_sin"], f["hour_cos"] = np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)
        f["day_sin"], f["day_cos"] = np.sin(2 * np.pi * day / 7), np.cos(2 * np.pi * day / 7)
        return f

    def _scale(self) -> pd.Series:
        """Typical size of recent traffic, known at the end of the previous hour."""
        prev = self.y.shift(1)
        return np.maximum(prev, 0.3 * prev.rolling(24, min_periods=12).mean()) + 3000

    def _usual(self, offset: int) -> pd.Series:
        """Median of the same hour of the day over the past 14 days."""
        return pd.concat([self.y.shift(24 * k + offset) for k in range(1, 15)], axis=1).median(axis=1)

    def _full(self) -> pd.DataFrame:
        y, p, q, scale = self.y, self.h.shift(1), self.q, self.scale
        f = self.simple.copy()
        rel = lambda s: ((s - p.tokens) / scale).clip(-5, 5)  # noqa: E731 - compared with the previous hour

        bins = p[BINS]  # end and shape of the previous hour
        for minutes in (5, 10, 15, 30):
            n = minutes // 5
            f[f"pace_last_{minutes}min"] = rel(bins.iloc[:, -n:].sum(axis=1, min_count=1) * (12 / n))
        f["unevenness"] = bins.std(axis=1) * 12 / scale
        f["lowest_5min"] = bins.min(axis=1) * 12 / scale
        f["slope"] = bins.mul(np.arange(12) - 5.5, axis=1).sum(axis=1, min_count=1) / scale

        f["log_scale"] = np.log(scale)  # recent level and volatility
        for k in (2, 3, 4):
            f[f"rel_lag_{k}h"] = rel(y.shift(k))
        for w in (3, 6, 24, 168):
            r = p.tokens.rolling(w, min_periods=max(w // 2, 1))
            f[f"rel_median_{w}h"], f[f"rel_mean_{w}h"] = rel(r.median()), rel(r.mean())
            if w > 3:
                f[f"rel_max_{w}h"] = rel(r.max())
                f[f"log_std_{w}h"] = np.log1p(p.tokens).rolling(w, min_periods=w // 2).std()

        now, before = self._usual(0), self._usual(1)  # usual daily pattern
        f["usual_level"] = rel(now)
        f["usual_change"] = ((now - before) / scale).clip(-5, 5)
        f["usual_change_log"] = np.log1p(now) - np.log1p(before)
        f["hour"] = f.index % 24

        f["log_requests"] = np.log1p(p.requests)  # type of traffic in the previous hour
        f["tokens_per_request"] = np.log1p(p.tokens / p.requests.clip(lower=1))
        f["api_share"] = p.api_tokens / p.tokens.clip(lower=1)
        f["response_share"] = p.resp_tokens / p.tokens.clip(lower=1)
        f["biggest_request"] = p.max_request / p.tokens.clip(lower=1)
        f["failure_rate"] = 1 - p.ok_requests / p.requests.clip(lower=1)

        f["other_lag_1h"] = np.log1p(q.tokens)  # the other LLM
        f["other_pace_last_10min"] = ((q.bin10 + q.bin11) * 6 - q.tokens) / (q.tokens + 3000)
        return f

    def target(self, option: str) -> tuple[pd.Series, Callable[[pd.Series], pd.Series]]:
        """The series the model learns, and the function that turns a forecast back into tokens."""
        y, prev, scale, season = self.y, self.y.shift(1), self.scale, self.season
        if option == "A":
            return np.log1p(y), lambda z: np.expm1(z)
        if option == "B":
            return (y - prev) / scale, lambda z: prev[z.index] + z * scale[z.index]
        return (y - prev) / scale - season, lambda z: prev[z.index] + (z + season[z.index]) * scale[z.index]


def fit_predict(F: Features, spec: Dict[str, Any], start: int, end: int):
    """Train on every usable hour before `start`, then forecast the hours from `start` to `end`."""
    idx = F.y.index
    train, test = F.usable & (idx < start), F.usable & (idx >= start) & (idx < end)
    target, to_tokens = F.target(spec["target"])
    weight = F.scale[train] ** spec["power"]
    model = clone(spec["make"]())
    model.fit(F.X[train], target[train], sample_weight=weight / weight.mean())
    z = pd.Series(model.predict(F.X[test]), index=idx[test])
    return to_tokens(z).clip(lower=0), model


def running_forecast(F: Features, spec: Dict[str, Any], start: int, end: int):
    """One-hour-ahead forecasts for [start, end), retraining every 24 hours (notebook section 3.5)."""
    blocks, model = [], None
    for s in range(start, end, RETRAIN_EVERY):
        pred, model = fit_predict(F, spec, s, min(s + RETRAIN_EVERY, end))
        blocks.append(pred)
    return pd.concat(blocks), model


def scores(y_true: np.ndarray, y_pred: np.ndarray, y_prev: np.ndarray) -> tuple[float, float]:
    """MASE and MSSE. The previous-hour forecast scores exactly 1 on both."""
    return (float(np.abs(y_true - y_pred).mean() / np.abs(y_true - y_prev).mean()),
            float(((y_true - y_pred) ** 2).mean() / ((y_true - y_prev) ** 2).mean()))


# ----------------------------------------------------------------------- pipeline


def run_forecast(cfg: ForecastConfig, hourly: Optional[Dict[str, pd.DataFrame]] = None) -> Dict[str, Any]:
    t0 = time.perf_counter()
    hourly = hourly if hourly is not None else load_hourly()
    spec = MODEL_SPECS[cfg.workload]
    F = Features(hourly, cfg.model_filter)
    out_share = output_token_share(cfg)
    n_hours = len(F.y)
    fc_start = n_hours - cfg.horizon  # the dashboard shows the last `horizon` hours of the trace
    bt_start = min(fc_start, n_hours - cfg.backtest_days * 24)

    pred, model = running_forecast(F, spec, bt_start, n_hours)
    metrics: Dict[str, Any] = {}
    if cfg.backtest_days > 0:
        bt = pred[pred.index < n_hours]
        a, p, prev = F.y[bt.index].to_numpy(), bt.to_numpy(), F.y.shift(1)[bt.index].to_numpy()
        mase, msse = scores(a, p, prev)
        metrics = {
            "backtest_days": cfg.backtest_days,
            "backtest_hours": int(len(bt)),
            "baseline": "previous hour",
            "mase_vs_previous_hour": round(mase, 4),
            "msse_vs_previous_hour": round(msse, 4),
            "mae_tokens_per_hour": round(float(np.abs(a - p).mean()), 1),
            "bias_pct": round(float((p.mean() - a.mean()) / a.mean() * 100), 2),
        }

    fc = pred[pred.index >= fc_start].reindex(range(fc_start, n_hours))
    if fc.isna().any():  # an hour the notebook could not score (missing data) -> carry the previous hour
        fc = fc.fillna(F.y.shift(1).reindex(fc.index)).ffill().bfill()
    ts = pd.DatetimeIndex(SYNTHETIC_BASE + pd.to_timedelta(fc.index, unit="h"))
    tok_per_hour = np.clip(fc.to_numpy(), 1.0, None)
    forecast = pd.DataFrame(
        {
            "forecast_ts": ts,
            "hour_of_day": ts.hour,
            "actual_tokens_per_hour": F.y.reindex(fc.index).to_numpy(),
            "tokens_per_hour": tok_per_hour.round(0),
            "tokens_per_sec": (tok_per_hour / 3600).round(4),
            "output_tokens_per_sec": (tok_per_hour / 3600 * out_share).round(4),
        }
    )
    train_idx = F.y.index[F.usable & (F.y.index < fc_start)]
    run = {
        "run_id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc),
        "workload": cfg.workload,
        "model": f"{spec['name']} ({TARGET_LABEL[spec['target']]}, 1 h ahead, retrained daily)",
        "source": "+".join(SOURCE_TABLES),
        "model_filter": cfg.model_filter,
        "horizon_hours": cfg.horizon,
        "train_start": (SYNTHETIC_BASE + pd.Timedelta(hours=int(train_idx[0]))).to_pydatetime(),
        "train_end": (SYNTHETIC_BASE + pd.Timedelta(hours=int(train_idx[-1]))).to_pydatetime(),
        "n_train_hours": int(len(train_idx)),
        "cap_tokens_per_hour": None,
        "output_share": round(out_share, 5),
        "metrics": metrics,
        "params": {**cfg.as_dict(), "model_filter": cfg.model_filter, "target_option": spec["target"],
                   "weight_power": spec["power"], "estimator": repr(model)},
        "runtime_s": round(time.perf_counter() - t0, 2),
    }
    return {"run": run, "forecast": forecast}


DDL = [
    f"""CREATE TABLE IF NOT EXISTS {RUNS_TABLE} (
        run_id              UUID PRIMARY KEY,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
        workload            TEXT NOT NULL,
        model               TEXT NOT NULL,
        source              TEXT NOT NULL,
        model_filter        TEXT NOT NULL,
        horizon_hours       INT NOT NULL,
        train_start         TIMESTAMP NOT NULL,
        train_end           TIMESTAMP NOT NULL,
        n_train_hours       INT NOT NULL,
        cap_tokens_per_hour DOUBLE PRECISION,
        output_share        DOUBLE PRECISION NOT NULL,
        metrics             JSONB,
        params              JSONB,
        runtime_s           DOUBLE PRECISION
    )""",
    f"""CREATE TABLE IF NOT EXISTS {FORECAST_TABLE} (
        run_id          UUID NOT NULL REFERENCES {RUNS_TABLE}(run_id) ON DELETE CASCADE,
        workload        TEXT NOT NULL,
        forecast_ts     TIMESTAMP NOT NULL,
        hour_of_day     SMALLINT NOT NULL,
        tokens_per_hour DOUBLE PRECISION NOT NULL,
        tokens_per_sec  DOUBLE PRECISION NOT NULL,
        output_tokens_per_sec DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (run_id, forecast_ts)
    )""",
    f"CREATE INDEX IF NOT EXISTS {RUNS_TABLE}_workload_created_idx ON {RUNS_TABLE} (workload, created_at DESC)",
]


def write_to_neon(result: Dict[str, Any]) -> None:
    eng = get_engine()
    if eng is None:
        raise RuntimeError("DATABASE_URL is not configured; cannot write forecast")
    run, fc = result["run"], result["forecast"]
    with eng.begin() as conn:  # one transaction: run + rows land together or not at all
        for stmt in DDL:
            conn.execute(text(stmt))
        conn.execute(
            text(
                f"""INSERT INTO {RUNS_TABLE} (run_id, created_at, workload, model, source, model_filter, horizon_hours,
                        train_start, train_end, n_train_hours, cap_tokens_per_hour, output_share, metrics, params, runtime_s)
                    VALUES (:run_id, :created_at, :workload, :model, :source, :model_filter, :horizon_hours,
                        :train_start, :train_end, :n_train_hours, :cap, :output_share, CAST(:metrics AS JSONB),
                        CAST(:params AS JSONB), :runtime_s)"""
            ),
            {
                **{k: run[k] for k in ("run_id", "created_at", "workload", "model", "source", "model_filter",
                                       "output_share", "horizon_hours", "train_start", "train_end", "n_train_hours", "runtime_s")},
                "cap": run["cap_tokens_per_hour"],
                "metrics": json.dumps(run["metrics"]),
                "params": json.dumps(run["params"], default=str),
            },
        )
        conn.execute(
            text(
                f"""INSERT INTO {FORECAST_TABLE} (run_id, workload, forecast_ts, hour_of_day, tokens_per_hour,
                        tokens_per_sec, output_tokens_per_sec)
                    VALUES (:run_id, :workload, :forecast_ts, :hour_of_day, :tokens_per_hour,
                        :tokens_per_sec, :output_tokens_per_sec)"""
            ),
            [
                {
                    "run_id": run["run_id"],
                    "workload": run["workload"],
                    "forecast_ts": r.forecast_ts.to_pydatetime(),
                    "hour_of_day": int(r.hour_of_day),
                    "tokens_per_hour": float(r.tokens_per_hour),
                    "tokens_per_sec": float(r.tokens_per_sec),
                    "output_tokens_per_sec": float(r.output_tokens_per_sec),
                }
                for r in fc.itertuples()
            ],
        )
    log.info("Wrote run %s (%d rows) to %s", run["run_id"], len(fc), FORECAST_TABLE)


# ---------------------------------------------------------------------------- CLI


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Train the notebook's models and write the hourly token forecast to Neon.")
    ap.add_argument("--workload", default="all", choices=["all", *WORKLOADS],
                    help="all (default) runs one model per workload")
    ap.add_argument("--horizon", type=int, default=24, help="hours shown on the dashboard (whole days, default 24)")
    ap.add_argument("--backtest-days", type=int, default=28, help="test days scored, as in the notebook (default 28)")
    ap.add_argument("--dry-run", action="store_true", help="don't write to Neon")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    hourly = load_hourly()
    workloads = list(WORKLOADS) if args.workload == "all" else [args.workload]
    for wl in workloads:
        cfg = ForecastConfig(workload=wl, horizon=args.horizon, backtest_days=args.backtest_days)
        result = run_forecast(cfg, hourly)
        run, fc = result["run"], result["forecast"]
        print(f"\n##### {WORKLOADS[wl]['label']} ({cfg.model_filter}): {run['model']} #####")
        print("=== Backtest (last %d days, 1 h ahead) ===" % cfg.backtest_days)
        print(json.dumps(run["metrics"], indent=2))
        print(f"=== Forecast (output share {run['output_share']:.1%}) ===")
        print(fc.to_string(index=False))
        print(f"Peak {fc.tokens_per_sec.max():,.1f} tok/s total, {fc.output_tokens_per_sec.max():,.1f} output "
              f"tok/s | runtime {run['runtime_s']}s")
        if args.dry_run:
            print("--dry-run: nothing written.")
        else:
            write_to_neon(result)
            print(f"Wrote run {run['run_id']} -> {FORECAST_TABLE} ({len(fc)} rows) + {RUNS_TABLE}")


if __name__ == "__main__":
    main()
