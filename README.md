# ⚡ Datacenter Fleet Dispatch Optimizer

Two LLM workloads, two forecasts, one facility. For each model stream
(GPT-3.5 and GPT-4), a LightGBM model forecasts next-day hourly token demand.
A single mixed-integer PuLP model then schedules Active / Idle / Off hardware
for every workload's pool, with an optional shared facility power cap. The
operator dashboard shows demand, fleet state, megawatts and dollars.

```
backend/app/hardware.py   Hardware profiles (sourced specs) + workload defaults
backend/app/forecast.py   LightGBM forecaster per workload: Neon history -> Neon forecast table
backend/app/data.py       Reads the latest forecast run per workload (synthetic fallback)
backend/app/optimizer.py  Joint multi-pool PuLP dispatch model
backend/app/main.py       FastAPI (config, forecast, optimize endpoints)
frontend/                 Next.js 15 (App Router, TypeScript, Tailwind v4, Recharts)
notebooks/                Model_Testing_v3.ipynb - forecasting research
legacy/                   Original Streamlit dashboard + optimizer notebook (reference only)
```

## Workloads and hardware

| Workload | `Model` value in Neon | Default hardware | Default fleet | Default demand scale |
|---|---|---|---|---|
| `gpt35` GPT-3.5 | `ChatGPT` | DGX H100 | 10,000 nodes | 6,000,000× |
| `gpt4` GPT-4 | `GPT-4` | GB200 NVL72 | 800 racks | 150,000× |

The default demand scales put each workload's peak at about 70% of its
default fleet.

Throughput is given in **output tokens/s per unit**, which is how benchmarks
report it. Each forecast of total tokens is converted using the measured
Response/Total token share for that stream (GPT-3.5 ≈ 13.3%, GPT-4 ≈ 15.3%).

| Hardware | Unit | Active / Idle / Off kW | GPT-3.5 tok/s | GPT-4 tok/s |
|---|---|---|---|---|
| DGX H100 | node (8 GPU) | 10.2 [SPOD] / 2.5* / 0.1* | 21,500 [MLPERF] | 28 [BW] |
| GB200 NVL72 | rack (72 GPU) | 120* / 15* / 1.0* | — (no published figure) | 8,352 [BW] |
| DGX B200 | node (8 GPU) | 14.3* / 3.4* / 0.15* | 86,048 [MLPERF] | 464 [BW] |

- **[SPOD]** NVIDIA DGX SuperPOD Data Center Design (DGX H100): 10.2 kW max per system.
- **[BW]** NVIDIA Blackwell datasheet, GPT-MoE-1.8T real-time inference, per-GPU output tok/s:
  H100 3.5, GB200 NVL72 116, B200 58. This is the proxy for GPT-4.
- **[MLPERF]** MLPerf Inference v4.1, Llama 2 70B (server): B200 10,756 tok/s/GPU, which is 4× H100 (≈ 2,690/GPU).
  Llama 2 70B stands in for GPT-3.5 because the two models score about the same (Llama 2 paper, Table 4:
  MMLU 68.9 vs 70.0).
- **\*** Assumed values. The UI marks these "assumed", and hovering any spec shows its source.

Pairings with no published figure are disabled in the UI. The API rejects
them with 422.

## Data flow

```
Neon: "historical_tokens(ds3)"      raw request logs, Model = 'ChatGPT' | 'GPT-4'
        │  python -m app.forecast   per workload: hourly aggregate -> burst cap -> LightGBM -> 24 h recursive forecast
        ▼
Neon: forecast_runs                 one row per (run, workload): training window, output_share, backtest metrics (JSONB)
Neon: token_demand_forecast         run_id, workload, forecast_ts, hour_of_day,
                                    tokens_per_hour, tokens_per_sec, output_tokens_per_sec
        │  POST /api/optimize       latest run per workload × demand scale -> one joint MILP
        ▼
Dashboard                           demand vs capacity per workload, fleet schedules, facility MW + $ per hour
```

## Quick start

Prereqs: Python 3.10+, Node 18.18+.

```bash
cp .env.example backend/.env   # then paste your Neon DATABASE_URL (backend/.env is gitignored)
```

**Produce forecasts.** This writes to Neon. The dashboard's "↻ Retrain forecasts" button does the same.
```bash
cd backend && .venv/bin/python -m app.forecast
```
Options:
- `--workload all|gpt35|gpt4` (default `all`)
- `--dry-run` (backtest and print only)
- `--horizon 168`
- `--source ds1and2`
- `--backtest-days 7`

**Terminal 1 — API (http://localhost:8000, docs at /docs)**
```bash
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/uvicorn app.main:app --reload --port 8000
```

**Terminal 2 — UI (http://localhost:3000)**
```bash
cd frontend && npm install && npm run dev
```

The API serves a synthetic 24-hour series for a workload, and the UI shows a
"Synthetic" badge, in any of these cases:
- `DATABASE_URL` is unset;
- the query fails;
- that workload has no forecast run yet.

## Forecasting model (`backend/app/forecast.py`)

This is a port of the LightGBM setup in `notebooks/Model_Testing_v3.ipynb`, run
on `lightgbm` directly. It trains once per workload on that workload's rows
(`WHERE "Model" = …`). Both series are reindexed to the same hourly span, so the
forecasts line up.

- **Series:** hourly totals. Zero hours are interpolated, and the run refuses series with more than 10% gaps.
- **Target:** bursts are capped at the 99.5th percentile of the training data, and the model is fitted on log(demand).
- **Features:** lags of 1, 2, 3, 24, 48 and 168 h; mean and std of the previous 24 h; hour and weekday sin/cos; a weekend flag.
- **Forecast:** recursive, multi-step (default 24 h, the next day).
- **Backtest:** runs on every forecast. It makes 7 rolling next-day forecasts and scores them against "repeat the last day". It reports:
  - MASE (below 1 beats the seasonal naive forecast);
  - daily peak-level error;
  - peak-hour hit rate.

  These go in `forecast_runs.metrics` and are shown on the Demand tab.

Current backtests on ds3:
- **GPT-3.5:** MASE 0.61. The bias is about −52%, because the model is fitted on log demand and so predicts close to the median.
- **GPT-4:** MASE 0.99, only marginally better than naive. The UI flags this.

**Demand scale.** The trace is a small sample, so forecasts are stored at raw
scale. The optimizer multiplies `output_tokens_per_sec` by each workload's
*demand scale* to represent facility traffic.

## Optimization model (`backend/app/optimizer.py`)

One MILP covers every pool over the whole horizon. For each pool *p* and hour *t*:

| | |
|---|---|
| Variables | `active, idle, off ∈ ℤ[0, N_p]`, slack `unserved ≥ 0`, `buffer_short ≥ 0` |
| Throughput | `active · tok/s · util_cap + unserved ≥ demand` |
| Fleet | `active + idle + off = N_p` |
| Warm buffer | `idle + buffer_short ≥ warm_buffer% · active` |
| Ramp (optional, API only) | `\|active_t − active_{t−1}\| ≤ max_ramp_units` |
| Facility cap (optional) | `PUE · Σ_p kW_p,t ≤ max_MW · 1000 + excess_t` |
| Objective | min Σ $/kWh · PUE · kW + penalties on slacks |

- **Why slacks:** they keep the model feasible. If demand exceeds the fleet or the cap, the UI reports shortfall hours instead of a solver error.
- **Power cap:** when the cap binds, both workloads shed load at equal priority per kW.
- **Speed:** a greedy dispatch is passed in as a warm start, so a solve takes about 0.2 s.

> PuLP ≥ 3 no longer bundles CBC, so `highspy` (HiGHS) is in requirements.

## API

`POST /api/optimize`
```json
{
  "electricity_rate": 0.12,
  "pue": 1.0,
  "facility_max_mw": null,
  "workloads": [
    { "workload": "gpt35", "hardware_type": "dgx_h100", "total_units": 10000,
      "utilization_cap": 80, "warm_buffer_pct": 5, "demand_scale": 6000000, "max_ramp_units": null },
    { "workload": "gpt4", "hardware_type": "gb200_nvl72", "total_units": 800,
      "utilization_cap": 80, "warm_buffer_pct": 5, "demand_scale": 150000, "max_ramp_units": null }
  ]
}
```
The response has two parts:
- **`pools[]`**, one per workload. Each pool has an hourly `schedule` and a `summary`:
  - schedule rows: demand, active/idle/off, utilization, MW, MWh, $, unserved;
  - summary: peak demand, peak active, energy, cost, always-on baseline and savings, shortfall hours;
  - also `data_source` and `forecast_run`.
- **`facility`**, which holds:
  - an hourly schedule with total and per-workload MW and $;
  - a summary with totals, peak MW, hours at the cap, solver status and solve time.

Other endpoints:

| Endpoint | What it does |
|---|---|
| `GET /api/config` | Hardware profiles (with sources) and workload defaults. |
| `POST /api/forecast/run` | Retrains and writes new runs. Body is optional: `workloads`, `source`, `horizon`, `backtest_days`. |
| `GET /api/forecast/latest` | Latest run and hourly rows per workload. |
| `GET /api/health` | Data source and active run id per workload. |

## Deploying

- **Forecast schedule:** run `python -m app.forecast` every day (cron, GitHub Actions or a Render cron job), so the optimizer always has the next day's forecasts.
- **Backend:** any Python host (Render, Fly.io, Railway).
  - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
  - Set `DATABASE_URL` and `CORS_ORIGINS=https://your-frontend.vercel.app`.
- **Frontend:** Vercel, with root directory `frontend/` and `NEXT_PUBLIC_API_URL=https://your-api.example.com`.
