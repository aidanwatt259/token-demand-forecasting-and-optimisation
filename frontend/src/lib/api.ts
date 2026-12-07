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
}

export interface Workload {
  id: WorkloadId;
  label: string;
  model_filter: string;
  default_hardware: HardwareId;
  default_units: number;
  default_demand_scale: number;
}

export interface AppConfig {
  hardware: HardwareProfile[];
  workloads: Workload[];
}

/** Mirror of backend/app/hardware.py so the sidebar renders before the API responds. */
export const CONFIG_FALLBACK: AppConfig = {
  hardware: [
    {
      id: "dgx_h100", name: "NVIDIA DGX H100 (8x H100)", unit: "node", gpus_per_unit: 8,
      active_kw: 10.2, idle_kw: 2.5, off_kw: 0.1, throughput: { gpt35: 21500, gpt4: 28 },
      sources: {}, assumed: ["idle_kw", "off_kw"],
    },
    {
      id: "gb200_nvl72", name: "NVIDIA GB200 NVL72 (72x B200, 36x Grace)", unit: "rack", gpus_per_unit: 72,
      active_kw: 120, idle_kw: 15, off_kw: 1, throughput: { gpt35: null, gpt4: 8352 },
      sources: {}, assumed: ["active_kw", "idle_kw", "off_kw"],
    },
    {
      id: "dgx_b200", name: "NVIDIA DGX B200 (8x B200)", unit: "node", gpus_per_unit: 8,
      active_kw: 14.3, idle_kw: 3.4, off_kw: 0.15, throughput: { gpt35: 86048, gpt4: 464 },
      sources: {}, assumed: ["active_kw", "idle_kw", "off_kw"],
    },
  ],
  workloads: [
    { id: "gpt35", label: "GPT-3.5", model_filter: "ChatGPT", default_hardware: "dgx_h100", default_units: 10000, default_demand_scale: 6000000 },
    { id: "gpt4", label: "GPT-4", model_filter: "GPT-4", default_hardware: "gb200_nvl72", default_units: 800, default_demand_scale: 150000 },
  ],
};

export interface WorkloadParams {
  workload: WorkloadId;
  hardware_type: HardwareId;
  total_units: number;
  utilization_cap: number; // percent
  warm_buffer_pct: number;
  demand_scale: number;
}

export interface OptimizeParams {
  electricity_rate: number;
  pue: number;
  facility_max_mw: number | null;
  workloads: WorkloadParams[];
}

export interface ForecastMetrics {
  backtest_days: number;
  mae_tokens_per_hour: number;
  mase_vs_repeat_day: number | null;
  bias_pct: number;
  cycle_peak_err_pct: number;
  peak_hour_hit_pct: number;
  naive_cycle_peak_err_pct: number;
  naive_peak_hour_hit_pct: number;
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

export type FacilityRow = { timestamp: string; power_mw: number; cost_usd: number } & Record<string, number | string>;

export interface FacilitySummary {
  total_energy_mwh: number;
  total_cost_usd: number;
  baseline_always_on_cost_usd: number;
  savings_vs_always_on_usd: number;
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
  pools: PoolResult[];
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
