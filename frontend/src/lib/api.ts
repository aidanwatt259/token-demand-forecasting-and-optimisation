// Empty string = same origin (the dashboard is served by the API itself in production).
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export type WorkloadId = "gpt35" | "gpt4";
export type HardwareId = "dgx_h100" | "gb200_nvl72" | "dgx_b200";

export interface HardwareProfile {
  id: HardwareId;
  name: string;
  unit: "node" | "rack";
  gpus_per_unit: number;
  active_kw: number;
  idle_kw: number;
  off_kw: number;
  /** Output tokens/sec per unit for each workload; null = no published figure. */
  throughput: Record<WorkloadId, number | null>;
  sources: Record<string, string>;
  assumed: string[];
  /** Fields derived from sources rather than published directly. */
  estimated: string[];
}

export interface Workload {
  id: WorkloadId;
  label: string;
  model_filter: string;
  /** Fleet size per hardware type that puts the forecast peak at ~70% of the fleet. */
  default_units: Record<HardwareId, number>;
  default_demand_scale: number;
}

export interface AppConfig {
  hardware: HardwareProfile[];
  workloads: Workload[];
  defaults: { workload: WorkloadId; hardware: HardwareId };
  /** False on the public deployment: the Retrain button is hidden. */
  retrain_enabled: boolean;
}

/** Mirror of backend/app/hardware.py so the sidebar renders before the API responds. */
export const CONFIG_FALLBACK: AppConfig = {
  hardware: [
    {
      id: "dgx_h100", name: "NVIDIA DGX H100 (8x H100)", unit: "node", gpus_per_unit: 8,
      active_kw: 10.2, idle_kw: 2.5, off_kw: 0.1, throughput: { gpt35: 21500, gpt4: 28 },
      sources: {}, assumed: ["idle_kw", "off_kw"], estimated: [],
    },
    {
      id: "gb200_nvl72", name: "NVIDIA GB200 NVL72 (72x B200, 36x Grace)", unit: "rack", gpus_per_unit: 72,
      active_kw: 120, idle_kw: 15, off_kw: 1, throughput: { gpt35: 1548864, gpt4: 8352 },
      sources: {}, assumed: ["active_kw", "idle_kw", "off_kw"], estimated: ["throughput.gpt35"],
    },
    {
      id: "dgx_b200", name: "NVIDIA DGX B200 (8x B200)", unit: "node", gpus_per_unit: 8,
      active_kw: 14.3, idle_kw: 3.4, off_kw: 0.15, throughput: { gpt35: 86048, gpt4: 464 },
      sources: {}, assumed: ["active_kw", "idle_kw", "off_kw"], estimated: [],
    },
  ],
  workloads: [
    {
      id: "gpt35", label: "GPT-3.5", model_filter: "ChatGPT", default_demand_scale: 5000000,
      default_units: { dgx_h100: 10000, dgx_b200: 2500, gb200_nvl72: 140 },
    },
    {
      id: "gpt4", label: "GPT-4", model_filter: "GPT-4", default_demand_scale: 250000,
      default_units: { dgx_h100: 240000, dgx_b200: 14500, gb200_nvl72: 800 },
    },
  ],
  defaults: { workload: "gpt4", hardware: "gb200_nvl72" },
  retrain_enabled: false,
};

/** One datacenter, one hardware type site-wide, one model stream. */
export interface OptimizeParams {
  workload: WorkloadId;
  hardware_type: HardwareId;
  total_units: number;
  utilization_cap: number; // percent
  warm_buffer_pct: number;
  demand_scale: number;
  electricity_rate: number;
  pue: number;
  facility_max_mw: number | null;
}

/** Fleet size and demand scale reset to the defaults for this stream/hardware pairing. */
export function withPairingDefaults(cfg: AppConfig, p: OptimizeParams): OptimizeParams {
  const wl = cfg.workloads.find((w) => w.id === p.workload)!;
  return { ...p, total_units: wl.default_units[p.hardware_type], demand_scale: wl.default_demand_scale };
}

export function defaultParams(cfg: AppConfig): OptimizeParams {
  return withPairingDefaults(cfg, {
    workload: cfg.defaults.workload,
    hardware_type: cfg.defaults.hardware,
    total_units: 0,
    utilization_cap: 80,
    warm_buffer_pct: 5,
    demand_scale: 0,
    electricity_rate: 0.12,
    pue: 1.2,
    facility_max_mw: null,
  });
}

/** Backtest over the last test days, 1 hour ahead (Step 4 notebook). Below 1 beats "same as previous hour". */
export interface ForecastMetrics {
  backtest_days: number;
  backtest_hours: number;
  baseline: string;
  mase_vs_previous_hour: number;
  msse_vs_previous_hour: number;
  mae_tokens_per_hour: number;
  bias_pct: number;
}

export interface ForecastRun {
  run_id: string;
  workload: WorkloadId;
  created_at: string;
  model: string;
  source: string;
  model_filter: string;
  horizon_hours: number;
  train_start: string;
  train_end: string;
  n_train_hours: number;
  output_share: number;
  metrics: ForecastMetrics;
  runtime_s: number;
}

export interface PoolRow {
  timestamp: string;
  demand_tps: number;
  active: number;
  idle: number;
  off: number;
  served_capacity_tps: number;
  unserved_tps: number;
  utilization_pct: number;
  power_mw: number;
  energy_mwh: number;
  cost_usd: number;
}

export interface PoolSummary {
  peak_demand_tps: number;
  peak_active: number;
  total_units: number;
  max_capacity_tps: number;
  tps_per_unit: number;
  total_energy_mwh: number;
  total_cost_usd: number;
  baseline_always_on_cost_usd: number;
  savings_vs_always_on_usd: number;
  savings_vs_always_on_pct: number;
  baseline_power_mw: number;
  baseline_energy_mwh: number;
  peak_power_mw: number;
  avg_utilization_pct: number;
  unserved_hours: number;
  unserved_share_pct: number;
}

export interface PoolResult {
  workload: WorkloadId;
  label: string;
  hardware: HardwareProfile;
  unit: "node" | "rack";
  schedule: PoolRow[];
  summary: PoolSummary;
  data_source: "neon" | "synthetic";
  forecast_run: ForecastRun | null;
}

export interface FacilityRow {
  timestamp: string;
  power_mw: number;
  cost_usd: number;
}

export interface FacilitySummary {
  total_energy_mwh: number;
  total_cost_usd: number;
  baseline_always_on_cost_usd: number;
  savings_vs_always_on_usd: number;
  savings_vs_always_on_pct: number;
  baseline_energy_mwh: number;
  energy_avoided_mwh: number;
  peak_power_mw: number;
  max_mw: number | null;
  hours_at_cap: number;
  cap_exceeded_hours: number;
  horizon_hours: number;
  interval_hours: number;
  solver_status: string;
  solve_time_ms: number;
}

export interface OptimizeResponse {
  pool: PoolResult;
  facility: { schedule: FacilityRow[]; summary: FacilitySummary };
  params: OptimizeParams;
}

async function errorDetail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((d: { msg?: string }) => d.msg ?? JSON.stringify(d)).join("; ");
    return JSON.stringify(body.detail);
  } catch {
    return `${res.status} ${res.statusText}`;
  }
}

export async function fetchConfig(): Promise<AppConfig> {
  const res = await fetch(`${API_URL}/api/config`);
  if (!res.ok) throw new Error(await errorDetail(res));
  return res.json();
}

export async function runOptimization(params: OptimizeParams, signal?: AbortSignal): Promise<OptimizeResponse> {
  const res = await fetch(`${API_URL}/api/optimize`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
    signal,
  });
  if (!res.ok) throw new Error(await errorDetail(res));
  return res.json();
}

/** Retrain one LightGBM model per workload on the Neon history (takes ~10-20 s). */
export async function retrainForecasts(): Promise<{ runs: ForecastRun[] }> {
  const res = await fetch(`${API_URL}/api/forecast/run`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  if (!res.ok) throw new Error(await errorDetail(res));
  return res.json();
}

export const WORKLOAD_COLOR: Record<WorkloadId, string> = {
  gpt35: "var(--wl-gpt35)",
  gpt4: "var(--wl-gpt4)",
};
