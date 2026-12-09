# ⚡ Datacenter Fleet Dispatch Optimizer

One datacenter, one hardware type for the whole site, one model stream at a
time. A LightGBM model per stream (GPT-3.5 and GPT-4) forecasts next-day hourly
token demand. A mixed-integer PuLP model then schedules the site's Active /
Idle / Off hardware hour by hour, with an optional facility power cap. The
operator dashboard switches between the two streams and between hardware
types, and shows demand, fleet state, megawatts and dollars.

```
backend/app/hardware.py   Hardware profiles (sourced specs) + workload defaults
backend/app/forecast.py   LightGBM forecaster per workload: Neon history -> Neon forecast table
backend/app/data.py       Reads the latest forecast run per workload (synthetic fallback)
backend/app/optimizer.py  PuLP dispatch model
backend/app/main.py       FastAPI (config, forecast, optimize endpoints)
frontend/                 Next.js 15 (App Router, TypeScript, Tailwind v4, Recharts)
notebooks/                Model_Testing_v3.ipynb - forecasting research
legacy/                   Original Streamlit dashboard + optimizer notebook (reference only)
```

## Workloads and hardware

The dashboard opens on GPT-4 on a GB200 NVL72 site. The operator picks the
model stream (GPT-3.5 or GPT-4) and the site's hardware type. Either change
resets the fleet size to a default that puts the forecast peak at about 70% of
the fleet; switching the stream also re-runs the optimizer straight away.

| Stream | `Model` value in Neon | Demand scale | DGX H100 | DGX B200 | GB200 NVL72 |
|---|---|---|---|---|---|
| `gpt35` GPT-3.5 | `ChatGPT` | 6,000,000× | 10,000 nodes | 2,500 nodes | 140 racks |
| `gpt4` GPT-4 | `GPT-4` | 150,000× | 240,000 nodes | 14,500 nodes | 800 racks |

Demand scale belongs to the stream, so changing hardware never changes the
demand, only how many machines it takes to serve it.

Throughput is given in **output tokens/s per unit**, which is how benchmarks
report it. Each forecast of total tokens is converted using the measured
Response/Total token share for that stream (GPT-3.5 ≈ 13.3%, GPT-4 ≈ 15.3%).

| Hardware | Unit | Active / Idle / Off kW | GPT-3.5 tok/s | GPT-4 tok/s |
|---|---|---|---|---|
| DGX H100 | node (8 GPU) | 10.2 [SPOD] / 2.5* / 0.1* | 21,500 [MLPERF] | 28 [BW] |
| GB200 NVL72 | rack (72 GPU) | 120* / 15* / 1.0* | 1,548,864 † | 8,352 [BW] |
| DGX B200 | node (8 GPU) | 14.3* / 3.4* / 0.15* | 86,048 [MLPERF] | 464 [BW] |

- **[SPOD]** NVIDIA DGX SuperPOD Data Center Design (DGX H100): 10.2 kW max per system.
- **[BW]** NVIDIA Blackwell datasheet, GPT-MoE-1.8T real-time inference, per-GPU output tok/s:
  H100 3.5, GB200 NVL72 116, B200 58. This is the proxy for GPT-4.
- **[MLPERF]** MLPerf Inference v4.1, Llama 2 70B (server): B200 10,756 tok/s/GPU, which is 4× H100 (≈ 2,690/GPU).
  Llama 2 70B stands in for GPT-3.5 because the two models score about the same (Llama 2 paper, Table 4:
  MMLU 68.9 vs 70.0).
- **†** Estimated, not published: MLPerf's B200 figure (10,756 tok/s/GPU) × the NVL72's 2× per-GPU
  advantage over B200 in [BW] (116 vs 58) × 72 GPUs. The UI marks it "estimated".
- **\*** Assumed values. The UI marks these "assumed", and hovering any spec shows its source.

## Data flow

```
Neon: "historical_tokens(ds3)"      raw request logs, Model = 'ChatGPT' | 'GPT-4'
        │  python -m app.forecast   per workload: hourly aggregate -> burst cap -> LightGBM -> 24 h recursive forecast
        ▼
Neon: forecast_runs                 one row per (run, workload): training window, output_share, backtest metrics (JSONB)
Neon: token_demand_forecast         run_id, workload, forecast_ts, hour_of_day,
                                    tokens_per_hour, tokens_per_sec, output_tokens_per_sec
        │  POST /api/optimize       latest run for the selected stream × demand scale -> MILP
        ▼
Dashboard                           one stream at a time: demand vs capacity, fleet schedule, MW + $ per hour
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

One MILP covers the site's fleet over the whole horizon. For each hour *t*:

| | |
|---|---|
| Variables | `active, idle, off ∈ ℤ[0, N]`, slack `unserved ≥ 0`, `buffer_short ≥ 0` |
| Throughput | `active · tok/s · util_cap + unserved ≥ demand` |
| Fleet | `active + idle + off = N` |
| Warm buffer | `idle + buffer_short ≥ warm_buffer% · active` |
| Ramp (optional, API only) | `\|active_t − active_{t−1}\| ≤ max_ramp_units` |
| Facility cap (optional) | `PUE · kW_t ≤ max_MW · 1000 + excess_t` |
| Objective | min Σ $/kWh · PUE · kW + penalties on slacks |

- **Why slacks:** they keep the model feasible. If demand exceeds the fleet or the cap, the UI reports shortfall hours instead of a solver error.
- **Power cap:** when the cap binds, the fleet is held at the cap and the extra demand shows as shortfall hours.
- **Speed:** a greedy dispatch is passed in as a warm start, so a solve takes about 0.2 s.

> PuLP ≥ 3 no longer bundles CBC, so `highspy` (HiGHS) is in requirements.

## API

`POST /api/optimize`: one stream on one site-wide hardware type.
```json
{
  "workload": "gpt4",
  "hardware_type": "gb200_nvl72",
  "total_units": 800,
  "utilization_cap": 80,
  "warm_buffer_pct": 5,
  "demand_scale": 150000,
  "max_ramp_units": null,
  "electricity_rate": 0.12,
  "pue": 1.0,
  "facility_max_mw": null
}
```
Every field is optional. `total_units` and `demand_scale` default to the
values in the table above for the chosen stream and hardware.

The response has two parts:
- **`pool`**: the hourly `schedule` (demand, active/idle/off, utilization, MW, MWh, $, unserved) and a `summary`
  (peak demand, peak active, energy, cost, shortfall hours), plus `data_source` and `forecast_run`. The summary also compares
  against an "every unit on" baseline (the whole fleet active at full power all day): `baseline_power_mw`,
  `baseline_energy_mwh`, `baseline_always_on_cost_usd`, `savings_vs_always_on_usd` and `savings_vs_always_on_pct`.
  The dashboard shows this as the "Saved by optimizer" tile and the hatched "avoided" area on the power chart.
- **`facility`**: a summary with totals, savings and `energy_avoided_mwh`, peak MW, hours at the cap, solver status and solve time.

Other endpoints:

| Endpoint | What it does |
|---|---|
| `GET /api/config` | Hardware profiles (with sources), stream defaults and the opening stream/hardware. |
| `POST /api/forecast/run` | Retrains and writes new runs. Body is optional: `workloads`, `source`, `horizon`, `backtest_days`. |
| `GET /api/forecast/latest` | Latest run and hourly rows per workload. |
| `GET /api/health` | Data source and active run id per workload. |

## Deploying

- **Forecast schedule:** run `python -m app.forecast` every day (cron, GitHub Actions or a Render cron job), so the optimizer always has the next day's forecasts.
- **Backend:** any Python host (Render, Fly.io, Railway).
  - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
  - Set `DATABASE_URL` and `CORS_ORIGINS=https://your-frontend.vercel.app`.
- **Frontend:** Vercel, with root directory `frontend/` and `NEXT_PUBLIC_API_URL=https://your-api.example.com`.
