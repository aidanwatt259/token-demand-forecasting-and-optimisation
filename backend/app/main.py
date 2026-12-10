"""FastAPI entrypoint: `uvicorn app.main:app --reload --port 8000` from /backend.

When FRONTEND_DIR points at the static Next.js export (frontend/out), the same
server also serves the dashboard, so one service and one URL host everything.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Dict, List, Literal, Optional

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .data import invalidate_cache, load_workload_demand
from .db import get_engine
from .forecast import ForecastConfig, load_hourly, run_forecast, write_to_neon
from .hardware import DEFAULT_HARDWARE, DEFAULT_WORKLOAD, HARDWARE_PROFILES, WORKLOADS, throughput
from .optimizer import Facility, Pool, optimize_facility

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Fleet Dispatch Optimizer", version="3.0.0")

# Retraining writes to Neon and is CPU-heavy: turn it off on a public deployment.
ALLOW_RETRAIN = os.getenv("ALLOW_RETRAIN", "true").strip().lower() in ("1", "true", "yes")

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


class OptimizeRequest(BaseModel):
    """One datacenter, one hardware type site-wide, one model stream."""

    workload: WorkloadId = DEFAULT_WORKLOAD
    hardware_type: HardwareId = DEFAULT_HARDWARE
    total_units: Optional[int] = Field(None, ge=1, le=500_000, description="Default: sized for the workload/hardware")
    utilization_cap: float = Field(80, gt=0, le=100, description="Percent (80) or fraction (0.8)")
    warm_buffer_pct: float = Field(5, ge=0, le=50)
    demand_scale: Optional[float] = Field(None, gt=0, le=1e10, description="Raw trace forecast -> facility traffic")
    max_ramp_units: Optional[int] = Field(None, ge=1)
    electricity_rate: float = Field(0.12, gt=0, le=5, description="$/kWh")
    pue: float = Field(1.2, ge=1.0, le=3.0, description="Facility overhead (cooling etc.): 1.2 = +20%")
    facility_max_mw: Optional[float] = Field(None, gt=0, le=10_000)

    @model_validator(mode="after")
    def _defaults_and_support(self):
        if throughput(self.hardware_type, self.workload) is None:
            raise ValueError(
                f"No {WORKLOADS[self.workload]['label']} throughput figure for "
                f"{HARDWARE_PROFILES[self.hardware_type]['name']}"
            )
        if self.total_units is None:
            self.total_units = WORKLOADS[self.workload]["default_units"][self.hardware_type]
        if self.demand_scale is None:
            self.demand_scale = WORKLOADS[self.workload]["default_demand_scale"]
        return self


class ForecastRequest(BaseModel):
    workloads: List[WorkloadId] = Field(default_factory=lambda: list(WORKLOADS))
    horizon: int = Field(24, ge=24, le=168, multiple_of=24)
    backtest_days: int = Field(28, ge=0, le=28)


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
    return {
        "hardware": list(HARDWARE_PROFILES.values()),
        "workloads": list(WORKLOADS.values()),
        "defaults": {"workload": DEFAULT_WORKLOAD, "hardware": DEFAULT_HARDWARE},
        "retrain_enabled": ALLOW_RETRAIN,
    }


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
        hourly = load_hourly()  # both LLMs' hourly tables, shared by the two models
        for wl in req.workloads:
            result = run_forecast(
                ForecastConfig(workload=wl, horizon=req.horizon, backtest_days=req.backtest_days), hourly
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
    """Retrain each workload's forecasting model on the Neon history and write fresh runs."""
    if not ALLOW_RETRAIN:
        raise HTTPException(status_code=403, detail="Retraining is disabled on this deployment")
    if get_engine() is None:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured")
    try:
        return await run_in_threadpool(_train_and_store, req)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logging.exception("Forecast run failed")
        raise HTTPException(status_code=500, detail=f"Forecast run failed: {exc}") from exc


@app.post("/api/optimize")
async def optimize(req: OptimizeRequest = OptimizeRequest()):
    df, source, run = load_workload_demand(req.workload)
    cap = req.utilization_cap / 100 if req.utilization_cap > 1 else req.utilization_cap
    pool = Pool(
        workload=req.workload,
        label=WORKLOADS[req.workload]["label"],
        hw=HARDWARE_PROFILES[req.hardware_type],
        tps_per_unit=float(throughput(req.hardware_type, req.workload)),
        demand=df["output_tokens_per_sec"].to_numpy(float) * req.demand_scale,
        total_units=req.total_units,
        utilization_cap=cap,
        warm_buffer=req.warm_buffer_pct / 100,
        max_ramp_units=req.max_ramp_units,
    )
    fac = Facility(electricity_rate=req.electricity_rate, pue=req.pue, max_mw=req.facility_max_mw)
    try:
        result = await run_in_threadpool(optimize_facility, df["timestamp"], [pool], fac)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    po = result["pools"][0]
    po["data_source"] = source
    po["forecast_run"] = run
    return {"pool": po, "facility": result["facility"], "params": req.model_dump()}


# Serve the static dashboard last, so every /api route above takes precedence.
_frontend_dir = os.getenv("FRONTEND_DIR")
if _frontend_dir and os.path.isdir(_frontend_dir):
    app.mount("/", StaticFiles(directory=_frontend_dir, html=True), name="frontend")
