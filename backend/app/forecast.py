"""Hourly token-demand forecaster (LightGBM) - production port of Model_Testing_v3.ipynb.

Pipeline
    1. Aggregate the raw BurstGPT request logs in Neon to an hourly series
       (one contiguous stretch; zero hours treated as gaps and interpolated).
    2. Cap one-off bursts at the 99.5th percentile of the training data.
    3. Model log(demand) with LightGBM on lags 1,2,3,24,48,168, the mean/std of
       the previous 24 h, and calendar features (hour / weekday sin-cos, weekend).
    4. Forecast recursively `horizon` hours past the last observed hour.
    5. Backtest: the same procedure from each of the last N day-starts, scored
       against "repeat the last day" (MASE < 1 beats seasonal naive), plus the
       notebook's daily peak-level error and peak-hour hit rate.
    6. Convert to OUTPUT tokens/sec with the workload's measured Response/Total
       token share, and write the forecast + run metadata to Neon, tagged by workload.

One model is trained per workload (GPT-3.5 = "ChatGPT" rows, GPT-4 = "GPT-4" rows).

The notebook drove LightGBM through PyCaret (`lightgbm_cds_dt`), which pins
numpy 1.26 / pandas 2.1 and can't be installed on a modern server. This module
uses lightgbm directly with the notebook's feature sets, so holdout numbers
will be close to - but not identical to - the notebook's.

Run from /backend:
    .venv/bin/python -m app.forecast                   # both workloads, next 24 h, write to Neon
    .venv/bin/python -m app.forecast --dry-run         # backtest + print, no write
    .venv/bin/python -m app.forecast --workload gpt4   # one workload only
"""

from __future__ import annotations

import argparse
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import lightgbm as lgb
import numpy as np
import pandas as pd
from sqlalchemy import text

from .db import get_engine, query_df
from .hardware import WORKLOADS

log = logging.getLogger(__name__)

# Neon tables holding the raw BurstGPT logs (names as created in the Neon project).
SOURCE_TABLES = {
    "ds3": "historical_tokens(ds3)",  # part3: Jun 13 - Sep 30 2024 (notebook's main series)
    "ds1and2": "historical_tokens(ds1and2)",  # part1+2: Nov 2023 - Feb 2024 (robustness set)
}
FORECAST_TABLE = "token_demand_forecast"
RUNS_TABLE = "forecast_runs"

SYNTHETIC_BASE = pd.Timestamp("2023-11-01")  # BurstGPT time zero -> real dates (notebook v3)
LAGS = [1, 2, 3, 24, 48, 168]
ROLL = 24
FEATURES = [f"lag_{l}" for l in LAGS] + [
    "roll_mean_24",
    "roll_std_24",
    "sin_hour",
    "cos_hour",
    "sin_dow",
    "cos_dow",
    "is_weekend",
]


@dataclass
class ForecastConfig:
    workload: str = "gpt35"  # key of hardware.WORKLOADS -> "Model" filter in Neon
    source: str = "ds3"
    horizon: int = 24  # hours to forecast (next day)
    cap_q: float = 0.995
    max_missing_frac: float = 0.10
    backtest_days: int = 7
    lgb_params: Dict[str, Any] = field(
        default_factory=lambda: dict(
            objective="regression",
            num_boost_round=600,
            learning_rate=0.03,
            num_leaves=31,
            min_data_in_leaf=20,
            bagging_fraction=0.8,
            bagging_freq=1,
            feature_fraction=0.9,
            lambda_l2=1.0,
            seed=42,
            deterministic=True,
            num_threads=2,
            verbose=-1,
        )
    )

    @property
    def model_filter(self) -> str:
        return WORKLOADS[self.workload]["model_filter"]


# --------------------------------------------------------------------------- data


def load_hourly_series(cfg: ForecastConfig) -> pd.Series:
    """Hourly total tokens, indexed by real timestamps, gaps interpolated."""
    if cfg.source not in SOURCE_TABLES:
        raise ValueError(f"Unknown source {cfg.source!r}; choose from {list(SOURCE_TABLES)}")
    table = SOURCE_TABLES[cfg.source]
    df = query_df(
        f'''SELECT floor("Timestamp" / 3600)::bigint AS t, sum("Total tokens")::float8 AS total_tokens
            FROM "{table}" WHERE "Model" = :model GROUP BY 1 ORDER BY 1''',
        {"model": cfg.model_filter},
    )
    if df.empty:
        raise RuntimeError(f"No rows in {table} for model {cfg.model_filter!r}")
    # Span of the whole table, so every workload's series ends on the same hour
    # and the forecasts for the two workloads line up.
    span = query_df(f'''SELECT floor(min("Timestamp") / 3600)::bigint AS lo,
                                floor(max("Timestamp") / 3600)::bigint AS hi FROM "{table}"''')

    s = df.set_index("t")["total_tokens"].astype(float)
    n_zero = int((s <= 0).sum())
    s = s.where(s > 0)
    full = np.arange(int(span.lo[0]), int(span.hi[0]) + 1)
    s = s.reindex(full)
    n_missing = int(s.isna().sum())
    if n_missing / len(s) > cfg.max_missing_frac:
        raise ValueError(
            f"{n_missing:,} of {len(s):,} hours missing - {table} is not one contiguous stretch."
        )
    s = s.interpolate(method="linear", limit_direction="both").clip(lower=1.0)
    s.index = pd.DatetimeIndex(SYNTHETIC_BASE + pd.to_timedelta(full, unit="h"), name="ts")
    s.name = "total_tokens"
    log.info(
        "Series %s/%s: %d hours (%s -> %s), zero hours %d, interpolated %d",
        cfg.source, cfg.model_filter, len(s), s.index[0], s.index[-1], n_zero, n_missing,
    )
    return s


def output_token_share(cfg: ForecastConfig) -> float:
    """Share of tokens that are generated (Response) tokens for this workload.

    Serving capacity is quoted in output tokens/sec, so the total-token forecast
    is converted with this measured ratio.
    """
    df = query_df(
        f'''SELECT sum("Response tokens")::float8 / NULLIF(sum("Total tokens"), 0) AS share
            FROM "{SOURCE_TABLES[cfg.source]}" WHERE "Model" = :model''',
        {"model": cfg.model_filter},
    )
    return float(df.share[0])


# ----------------------------------------------------------------------- features


def _calendar(ts: pd.DatetimeIndex) -> np.ndarray:
    h, d = ts.hour.to_numpy(), ts.day_of_week.to_numpy()
    return np.column_stack(
        [
            np.sin(2 * np.pi * h / 24),
            np.cos(2 * np.pi * h / 24),
            np.sin(2 * np.pi * d / 7),
            np.cos(2 * np.pi * d / 7),
            (d >= 5).astype(float),
        ]
    )


def build_training_frame(y_log: pd.Series) -> pd.DataFrame:
    """Feature matrix for every hour with a full 168 h history (no leakage)."""
    X = pd.DataFrame(index=y_log.index)
    for l in LAGS:
        X[f"lag_{l}"] = y_log.shift(l)
    prev = y_log.shift(1)
    X["roll_mean_24"] = prev.rolling(ROLL).mean()
    X["roll_std_24"] = prev.rolling(ROLL).std()
    X[["sin_hour", "cos_hour", "sin_dow", "cos_dow", "is_weekend"]] = _calendar(y_log.index)
    X["y"] = y_log
    return X.dropna()


def fit_model(y_log: pd.Series, params: Dict[str, Any]) -> lgb.Booster:
    # Native LightGBM API (the sklearn wrapper would add a scikit-learn dependency).
    frame = build_training_frame(y_log)
    p = dict(params)
    rounds = p.pop("num_boost_round")
    return lgb.train(p, lgb.Dataset(frame[FEATURES], frame["y"]), num_boost_round=rounds)


def recursive_forecast(model: lgb.Booster, y_log: pd.Series, horizon: int) -> pd.Series:
    """Forecast `horizon` hours ahead, feeding predictions back in as lags."""
    hist = list(y_log.to_numpy()[-max(LAGS + [ROLL]) :])
    future_idx = pd.date_range(y_log.index[-1] + pd.Timedelta(hours=1), periods=horizon, freq="h")
    cal = _calendar(future_idx)
    out = []
    for h in range(horizon):
        window = np.asarray(hist[-ROLL:])
        row = [hist[-l] for l in LAGS] + [window.mean(), window.std(ddof=1)] + list(cal[h])
        pred = float(model.predict(pd.DataFrame([row], columns=FEATURES))[0])
        hist.append(pred)
        out.append(pred)
    return pd.Series(out, index=future_idx)


def cap_bursts(y: pd.Series, q: float) -> tuple[pd.Series, float]:
    cap = float(y.quantile(q))
    return y.clip(upper=cap), cap


# ------------------------------------------------------------------------ metrics


def cycle_peak_err_pct(yt: np.ndarray, yp: np.ndarray, block: int = 24) -> float:
    errs = [
        abs(yp[s : s + block].max() - yt[s : s + block].max()) / yt[s : s + block].max() * 100
        for s in range(0, len(yt) - block + 1, block)
        if yt[s : s + block].max() > 0
    ]
    return float(np.mean(errs)) if errs else float("nan")


def peak_hour_hit_rate(yt: np.ndarray, yp: np.ndarray, block: int = 24, tol: int = 1) -> float:
    hits = []
    for s in range(0, len(yt) - block + 1, block):
        p = yp[s : s + block]
        if np.ptp(p) < 0.05 * np.mean(p):
            hits.append(False)
            continue
        d = abs(int(np.argmax(yt[s : s + block])) - int(np.argmax(p)))
        hits.append(min(d, block - d) <= tol)
    return float(np.mean(hits) * 100) if hits else float("nan")


def backtest(y_raw: pd.Series, cfg: ForecastConfig) -> Dict[str, Any]:
    """Rolling-origin backtest: forecast each of the last N days from the data before it."""
    h = 24
    n = len(y_raw)
    actual, pred, naive = [], [], []
    for k in range(cfg.backtest_days, 0, -1):
        origin = n - k * h
        train_raw = y_raw.iloc[:origin]
        train, cap = cap_bursts(train_raw, cfg.cap_q)  # cap from training data only
        model = fit_model(np.log(train), cfg.lgb_params)
        p = np.exp(recursive_forecast(model, np.log(train), h).to_numpy())
        a = y_raw.iloc[origin : origin + h].clip(upper=cap).to_numpy()
        actual.append(a)
        pred.append(p)
        naive.append(train.to_numpy()[-h:])  # "repeat the last day"
    a, p, nv = map(np.concatenate, (actual, pred, naive))
    mae = float(np.mean(np.abs(a - p)))
    naive_mae = float(np.mean(np.abs(a - nv)))
    return {
        "backtest_days": cfg.backtest_days,
        "mae_tokens_per_hour": round(mae, 1),
        "mase_vs_repeat_day": round(mae / naive_mae, 4) if naive_mae > 0 else None,
        "naive_mae_tokens_per_hour": round(naive_mae, 1),
        "bias_pct": round(float((p.mean() - a.mean()) / a.mean() * 100), 2),
        "cycle_peak_err_pct": round(cycle_peak_err_pct(a, p), 2),
        "peak_hour_hit_pct": round(peak_hour_hit_rate(a, p), 1),
        "naive_cycle_peak_err_pct": round(cycle_peak_err_pct(a, nv), 2),
        "naive_peak_hour_hit_pct": round(peak_hour_hit_rate(a, nv), 1),
    }


# ----------------------------------------------------------------------- pipeline


def run_forecast(cfg: ForecastConfig) -> Dict[str, Any]:
    t0 = time.perf_counter()
    y_raw = load_hourly_series(cfg)
    out_share = output_token_share(cfg)
    metrics = backtest(y_raw, cfg) if cfg.backtest_days > 0 else {}

    y_clean, cap = cap_bursts(y_raw, cfg.cap_q)
    model = fit_model(np.log(y_clean), cfg.lgb_params)
    fc_log = recursive_forecast(model, np.log(y_clean), cfg.horizon)
    tok_per_hour = np.clip(np.exp(fc_log.to_numpy()), 1.0, None)

    forecast = pd.DataFrame(
        {
            "forecast_ts": fc_log.index,
            "hour_of_day": fc_log.index.hour,
            "tokens_per_hour": tok_per_hour.round(0),
            "tokens_per_sec": (tok_per_hour / 3600).round(4),
            "output_tokens_per_sec": (tok_per_hour / 3600 * out_share).round(4),
        }
    )
    importance = dict(
        sorted(zip(FEATURES, model.feature_importance("gain").round(1).tolist()), key=lambda kv: -kv[1])
    )
    run = {
        "run_id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc),
        "workload": cfg.workload,
        "model": "lightgbm (lags+rolling+calendar, log, recursive)",
        "source": cfg.source,
        "model_filter": cfg.model_filter,
        "horizon_hours": cfg.horizon,
        "train_start": y_raw.index[0].to_pydatetime(),
        "train_end": y_raw.index[-1].to_pydatetime(),
        "n_train_hours": int(len(y_raw)),
        "cap_tokens_per_hour": round(cap, 1),
        "output_share": round(out_share, 5),
        "metrics": metrics,
        "params": {**asdict(cfg), "model_filter": cfg.model_filter, "feature_importance_gain": importance},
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
    ap = argparse.ArgumentParser(description="Train LightGBM and write the hourly token forecast to Neon.")
    ap.add_argument("--source", default="ds3", choices=list(SOURCE_TABLES))
    ap.add_argument("--workload", default="all", choices=["all", *WORKLOADS],
                    help="all (default) runs one model per workload")
    ap.add_argument("--horizon", type=int, default=24, help="hours ahead (default 24 = next day)")
    ap.add_argument("--backtest-days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true", help="don't write to Neon")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    workloads = list(WORKLOADS) if args.workload == "all" else [args.workload]
    for wl in workloads:
        cfg = ForecastConfig(workload=wl, source=args.source, horizon=args.horizon,
                             backtest_days=args.backtest_days)
        result = run_forecast(cfg)
        run, fc = result["run"], result["forecast"]
        print(f"\n##### {WORKLOADS[wl]['label']} ({cfg.model_filter}) #####")
        print("=== Backtest (last %d days, 24 h recursive) ===" % cfg.backtest_days)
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
