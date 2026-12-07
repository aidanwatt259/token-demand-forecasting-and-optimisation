"""Per-workload demand loader for the optimizer.

Source of truth: the latest LightGBM run per workload written by `app.forecast`
    forecast_runs(run_id, workload, created_at, output_share, metrics, ...)
    token_demand_forecast(run_id, workload, forecast_ts, tokens_per_sec, output_tokens_per_sec, ...)

Values are at the raw BurstGPT-trace scale; the optimizer multiplies them by the
operator's per-workload demand scale. If Neon is unreachable or a workload has no
forecast yet, a deterministic synthetic series (same raw scale) is used for it.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from .db import get_engine, query_df
from .hardware import WORKLOADS

log = logging.getLogger(__name__)

LATEST_FORECAST_SQL = """
    SELECT f.forecast_ts AS timestamp, f.tokens_per_sec, f.output_tokens_per_sec
    FROM token_demand_forecast f
    WHERE f.run_id = (SELECT run_id FROM forecast_runs WHERE workload = :wl
                      ORDER BY created_at DESC LIMIT 1)
    ORDER BY f.forecast_ts
"""
LATEST_RUN_SQL = """
    SELECT run_id::text, workload, created_at, model, source, model_filter, horizon_hours,
           train_start, train_end, n_train_hours, output_share, metrics, runtime_s
    FROM forecast_runs WHERE workload = :wl ORDER BY created_at DESC LIMIT 1
"""
CACHE_TTL_SECONDS = 300

# Synthetic fallback: diurnal shape, raw scale near the real forecasts' peaks.
_SYNTH = {"gpt35": (20.0, 0.133, 6), "gpt4": (25.0, 0.153, 8)}  # peak output tok/s, output share, phase

DemandResult = Tuple[pd.DataFrame, str, Optional[Dict[str, Any]]]
_cache: Dict[str, Tuple[float, DemandResult]] = {}


def synthetic_demand(workload: str) -> pd.DataFrame:
    peak_out, share, phase = _SYNTH[workload]
    dates = pd.date_range(start="2024-10-01", periods=24, freq="h")
    diurnal = 0.55 + 0.35 * np.sin((dates.hour - phase) * np.pi / 12)
    noise = np.random.default_rng(42 + phase).normal(0, 0.04, size=len(dates))
    out = np.clip((diurnal + noise) / 0.94 * peak_out, 0.1 * peak_out, None)
    return pd.DataFrame(
        {"timestamp": dates, "tokens_per_sec": (out / share).round(4), "output_tokens_per_sec": out.round(4)}
    )


def _jsonable_run(row: Dict[str, Any]) -> Dict[str, Any]:
    for k in ("created_at", "train_start", "train_end"):
        if row.get(k) is not None:
            row[k] = pd.Timestamp(row[k]).isoformat()
    return row


def invalidate_cache() -> None:
    _cache.clear()


def load_workload_demand(workload: str, force_refresh: bool = False) -> DemandResult:
    """Return (dataframe, source, run_metadata) for one workload. source: 'neon' | 'synthetic'."""
    if workload not in WORKLOADS:
        raise KeyError(workload)
    hit = _cache.get(workload)
    if not force_refresh and hit and time.time() - hit[0] < CACHE_TTL_SECONDS:
        df, src, run = hit[1]
        return df.copy(), src, run

    df: Optional[pd.DataFrame] = None
    run: Optional[Dict[str, Any]] = None
    source = "synthetic"
    if get_engine() is not None:
        try:
            df = query_df(LATEST_FORECAST_SQL, {"wl": workload})
            if df.empty:
                log.warning("No %s forecast in Neon yet (run `python -m app.forecast`); using synthetic", workload)
                df = None
            else:
                df["timestamp"] = pd.to_datetime(df["timestamp"])
                for c in ("tokens_per_sec", "output_tokens_per_sec"):
                    df[c] = pd.to_numeric(df[c]).fillna(0.0)
                runs = query_df(LATEST_RUN_SQL, {"wl": workload})
                run = _jsonable_run(runs.iloc[0].to_dict()) if not runs.empty else None
                source = "neon"
        except Exception as exc:  # noqa: BLE001 - any DB failure => fallback
            log.warning("Neon forecast query failed for %s (%s); using synthetic", workload, exc)
            df = None

    if df is None:
        df = synthetic_demand(workload)

    _cache[workload] = (time.time(), (df, source, run))
    return df.copy(), source, run
