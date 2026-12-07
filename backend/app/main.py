"""FastAPI entrypoint: `uvicorn app.main:app --reload --port 8000` from /backend."""

from __future__ import annotations

import logging
import os
import threading
from typing import Dict, List, Literal, Optional

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator

from .data import invalidate_cache, load_workload_demand
from .db import get_engine
from .forecast import ForecastConfig, run_forecast, write_to_neon
from .hardware import HARDWARE_PROFILES, WORKLOADS, throughput
from .optimizer import Facility, Pool, optimize_facility

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Fleet Dispatch Optimizer", version="2.0.0")

_origins = os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _origins.split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

WorkloadId = Literal["gpt35", "gpt4"]
HardwareId = Literal["dgx_h100", "gb200_nvl72", "dgx_b200"]


class WorkloadParams(BaseModel):
    workload: WorkloadId
    hardware_type: HardwareId
    total_units: int = Field(..., ge=1, le=500_000)
    utilization_cap: float = Field(80, gt=0, le=100, description="Percent (80) or fraction (0.8)")
    warm_buffer_pct: float = Field(5, ge=0, le=50)
    demand_scale: float = Field(..., gt=0, le=1e10, description="Raw trace forecast -> facility traffic")
    max_ramp_units: Optional[int] = Field(None, ge=1)

    @model_validator(mode="after")
    def _supported(self):
        if throughput(self.hardware_type, self.workload) is None:
            raise ValueError(
                f"No published {WORKLOADS[self.workload]['label']} throughput for "
                f"{HARDWARE_PROFILES[self.hardware_type]['name']}"
            )
        return self


class OptimizeRequest(BaseModel):
    electricity_rate: float = Field(0.12, gt=0, le=5, description="$/kWh")
    pue: float = Field(1.0, ge=1.0, le=3.0)
    facility_max_mw: Optional[float] = Field(None, gt=0, le=10_000)
    workloads: List[WorkloadParams] = Field(
        default_factory=lambda: [
            WorkloadParams(
                workload=w["id"],
                hardware_type=w["default_hardware"],
                total_units=w["default_units"],
                demand_scale=w["default_demand_scale"],
            )
            for w in WORKLOADS.values()
        ],
        min_length=1,
    )

    @model_validator(mode="after")
    def _unique(self):
        ids = [w.workload for w in self.workloads]
        if len(ids) != len(set(ids)):
            raise ValueError("each workload may appear only once")
        return self


class ForecastRequest(BaseModel):
    workloads: List[WorkloadId] = Field(default_factory=lambda: list(WORKLOADS))
    source: Literal["ds3", "ds1and2"] = "ds3"
    horizon: int = Field(24, ge=1, le=168)
    backtest_days: int = Field(7, ge=0, le=21)


_forecast_lock = threading.Lock()


@app.get("/api/health")
def health():
    out = {}
    for wl in WORKLOADS:
        _, source, run = load_workload_demand(wl)
        out[wl] = {"data_source": source, "forecast_run_id": run and run["run_id"]}
    return {"status": "ok", "workloads": out}


@app.get("/api/config")
def config():
    """Hardware profiles (with sources) and workload defaults for the UI."""
    return {"hardware": list(HARDWARE_PROFILES.values()), "workloads": list(WORKLOADS.values())}


@app.get("/api/forecast/latest")
def forecast_latest():
    res: Dict[str, dict] = {}
    for wl in WORKLOADS:
        df, source, run = load_workload_demand(wl, force_refresh=True)
        res[wl] = {
            "data_source": source,
            "run": run,
            "rows": [
                {"timestamp": t.isoformat(), "tokens_per_sec": float(a), "output_tokens_per_sec": float(b)}
                for t, a, b in zip(df["timestamp"], df["tokens_per_sec"], df["output_tokens_per_sec"])
            ],
        }
    return res


def _train_and_store(req: ForecastRequest):
    if not _forecast_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A forecast run is already in progress")
    try:
        runs = []
        for wl in req.workloads:
            result = run_forecast(
                ForecastConfig(workload=wl, source=req.source, horizon=req.horizon, backtest_days=req.backtest_days)
            )
            write_to_neon(result)
            run = dict(result["run"])
            for k in ("created_at", "train_start", "train_end"):
                run[k] = run[k].isoformat()
            run.pop("params", None)
            runs.append(run)
        invalidate_cache()
        return {"runs": runs}
    finally:
        _forecast_lock.release()


@app.post("/api/forecast/run")
async def forecast_run(req: ForecastRequest = ForecastRequest()):
    """Retrain one LightGBM model per workload on the Neon history and write fresh runs."""
    if get_engine() is None:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
    try:
        return await run_in_threadpool(_train_and_store, req)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logging.exception("Forecast run failed")
        raise HTTPException(status_code=500, detail=f"Forecast run failed: {exc}") from exc


def _align(frames: Dict[str, pd.DataFrame]) -> pd.Series:
    """Common timeline for all workloads (inner join on timestamp)."""
    common = None
    for df in frames.values():
        ts = set(df["timestamp"])
        common = ts if common is None else common & ts
    if not common:
        raise HTTPException(status_code=409, detail="Workload forecasts do not share any timestamps")
    return pd.Series(sorted(common))


@app.post("/api/optimize")
async def optimize(req: OptimizeRequest):
    frames, sources, runs = {}, {}, {}
    for w in req.workloads:
        frames[w.workload], sources[w.workload], runs[w.workload] = load_workload_demand(w.workload)
    timeline = _align(frames)

    pools = []
    for w in req.workloads:
        df = frames[w.workload].set_index("timestamp").loc[timeline]
        cap = w.utilization_cap / 100 if w.utilization_cap > 1 else w.utilization_cap
        pools.append(
            Pool(
                workload=w.workload,
                label=WORKLOADS[w.workload]["label"],
                hw=HARDWARE_PROFILES[w.hardware_type],
                tps_per_unit=float(throughput(w.hardware_type, w.workload)),
                demand=df["output_tokens_per_sec"].to_numpy(float) * w.demand_scale,
                total_units=w.total_units,
                utilization_cap=cap,
                warm_buffer=w.warm_buffer_pct / 100,
                max_ramp_units=w.max_ramp_units,
            )
        )
    fac = Facility(electricity_rate=req.electricity_rate, pue=req.pue, max_mw=req.facility_max_mw)
    try:
        result = await run_in_threadpool(optimize_facility, timeline, pools, fac)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    for po in result["pools"]:
        po["data_source"] = sources[po["workload"]]
        po["forecast_run"] = runs[po["workload"]]
    result["params"] = req.model_dump()
    return result
