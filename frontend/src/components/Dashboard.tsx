"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  API_URL,
  CONFIG_FALLBACK,
  WORKLOAD_COLOR,
  fetchConfig,
  retrainForecasts,
  runOptimization,
  type AppConfig,
  type OptimizeParams,
  type OptimizeResponse,
} from "@/lib/api";
import { fmtCompact, fmtInt, fmtNum, fmtTime, fmtUsd, resultToCsv } from "@/lib/format";
import Sidebar from "./Sidebar";
import KpiStrip from "./KpiStrip";
import ForecastCard from "./ForecastCard";
import { DemandChart, FacilityCostChart, FacilityPowerChart, FleetChart, FLEET_STATES, Legend } from "./Charts";

function defaultParams(cfg: AppConfig): OptimizeParams {
  return {
    electricity_rate: 0.12,
    pue: 1.0,
    facility_max_mw: null,
    workloads: cfg.workloads.map((w) => ({
      workload: w.id,
      hardware_type: w.default_hardware,
      total_units: w.default_units,
      utilization_cap: 80,
      warm_buffer_pct: 5,
      demand_scale: w.default_demand_scale,
    })),
  };
}

const TABS = [
  { id: "demand", label: "Token Demand Forecast" },
  { id: "fleet", label: "Fleet Dispatch Schedule" },
  { id: "power", label: "Power & Cost Analysis" },
] as const;
type TabId = (typeof TABS)[number]["id"];

function Panel({
  title,
  subtitle,
  right,
  children,
  height = "h-[320px] sm:h-[360px]",
}: {
  title: React.ReactNode;
  subtitle?: string;
  right?: React.ReactNode;
  children: React.ReactNode;
  height?: string;
}) {
  return (
    <section className="flex min-w-0 flex-col rounded-lg border border-line bg-surface">
      <header className="flex flex-wrap items-start justify-between gap-3 px-4 pb-2 pt-3.5">
        <div>
          <h2 className="text-sm font-semibold text-ink">{title}</h2>
          {subtitle && <p className="mt-0.5 text-xs text-ink-3">{subtitle}</p>}
        </div>
        {right}
      </header>
      <div className={`${height} px-2 pb-3`}>{children}</div>
    </section>
  );
}

function WorkloadTitle({ workload, label, hw }: { workload: keyof typeof WORKLOAD_COLOR; label: string; hw: string }) {
  return (
    <span className="flex items-center gap-2">
      <span className="h-2.5 w-2.5 rounded-full" style={{ background: WORKLOAD_COLOR[workload] }} />
      {label}
      <span className="font-normal text-ink-3">· {hw}</span>
    </span>
  );
}

function ThemeToggle() {
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  // The inline script in layout.tsx already applied any saved theme before paint.
  useEffect(() => {
    if (document.documentElement.dataset.theme === "light") setTheme("light");
  }, []);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem("theme", next);
    } catch {}
  };
  return (
    <button
      onClick={toggle}
      className="rounded-md border border-line-strong px-2.5 py-1.5 text-xs text-ink-2 transition hover:text-ink"
      aria-label="Toggle color theme"
    >
      {theme === "dark" ? "☀ Light" : "☾ Dark"}
    </button>
  );
}

export default function Dashboard() {
  const [config, setConfig] = useState<AppConfig>(CONFIG_FALLBACK);
  const [params, setParams] = useState<OptimizeParams>(() => defaultParams(CONFIG_FALLBACK));
  const [ranParams, setRanParams] = useState<OptimizeParams | null>(null);
  const [result, setResult] = useState<OptimizeResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>("demand");
  const [showTable, setShowTable] = useState(false);
  const [retraining, setRetraining] = useState(false);
  const [retrainError, setRetrainError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const run = useCallback(async (p: OptimizeParams) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setLoading(true);
    setError(null);
    try {
      const res = await runOptimization(p, ctrl.signal);
      setResult(res);
      setRanParams(p);
    } catch (e) {
      if ((e as Error).name === "AbortError") return;
      const msg = (e as Error).message;
      setError(
        msg === "Failed to fetch" || msg.includes("NetworkError")
          ? `Cannot reach the optimizer API at ${API_URL}. Is the FastAPI backend running?`
          : msg,
      );
    } finally {
      if (abortRef.current === ctrl) setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchConfig()
      .then((cfg) => setConfig(cfg))
      .catch(() => {});
    run(defaultParams(CONFIG_FALLBACK));
    return () => abortRef.current?.abort();
  }, [run]);

  const retrain = async () => {
    setRetraining(true);
    setRetrainError(null);
    try {
      await retrainForecasts();
      await run(ranParams ?? params); // re-optimize on the fresh forecasts
    } catch (e) {
      const msg = (e as Error).message;
      setRetrainError(msg === "Failed to fetch" ? `Cannot reach the API at ${API_URL}.` : msg);
    } finally {
      setRetraining(false);
    }
  };

  const exportCsv = () => {
    if (!result) return;
    const blob = new Blob([resultToCsv(result)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `facility_dispatch_${result.facility.schedule[0]?.timestamp.slice(0, 10) ?? "plan"}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const dirty = ranParams !== null && JSON.stringify(ranParams) !== JSON.stringify(params);
  const fac = result?.facility;
  const pools = result?.pools ?? [];
  const allNeon = pools.length > 0 && pools.every((p) => p.data_source === "neon");
  const dimmed = loading && result ? "opacity-60 transition" : "transition";

  return (
    <div className="flex min-h-screen flex-col lg:flex-row">
      <Sidebar config={config} params={params} onChange={setParams} onRun={() => run(params)} loading={loading} dirty={dirty} />

      <main className="min-w-0 flex-1 lg:h-screen lg:overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-4 px-4 py-5 sm:px-6">
          {/* Header */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-lg font-semibold tracking-tight">Datacenter Hardware Dispatch</h1>
              <p className="text-xs text-ink-3">
                {result
                  ? `${pools.map((p) => `${p.label} on ${fmtInt(p.summary.total_units)} × ${p.hardware.name.split(" (")[0]}`).join("  ·  ")}  ·  $${ranParams?.electricity_rate}/kWh`
                  : "Per-workload LightGBM forecasts → mixed-integer dispatch (PuLP)"}
              </p>
            </div>
            <div className="flex items-center gap-2 text-xs">
              {fac && (
                <>
                  <span className="flex items-center gap-1.5 rounded-md border border-line px-2.5 py-1.5 text-ink-2">
                    <span className={`h-1.5 w-1.5 rounded-full ${allNeon ? "bg-good" : "bg-warning"}`} />
                    {allNeon ? "Live Neon forecasts" : "Synthetic forecast in use"}
                  </span>
                  <span className="hidden rounded-md border border-line px-2.5 py-1.5 text-ink-2 sm:inline">
                    Solver {fac.summary.solver_status} · {fmtInt(fac.summary.solve_time_ms)} ms
                  </span>
                </>
              )}
              <ThemeToggle />
            </div>
          </div>

          {error && (
            <div role="alert" className="rounded-md border border-critical/40 bg-critical/10 px-4 py-3 text-sm text-ink">
              <span className="font-medium text-critical">Optimization failed.</span> {error}
            </div>
          )}

          <div className={dimmed}>
            <KpiStrip result={result} />
          </div>

          <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-line">
            {TABS.map((t) => (
              <button
                key={t.id}
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => setTab(t.id)}
                className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm transition ${
                  tab === t.id ? "border-accent font-medium text-ink" : "border-transparent text-ink-3 hover:text-ink-2"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          <div className={`flex flex-col gap-4 ${dimmed}`}>
            {!result && !error && (
              <div className="grid h-[400px] place-items-center rounded-lg border border-line bg-surface text-sm text-ink-3">
                <span className="flex items-center gap-2">
                  <span className="h-4 w-4 animate-spin rounded-full border-2 border-line-strong border-t-accent" />
                  Running optimizer…
                </span>
              </div>
            )}

            {result && tab === "demand" && (
              <>
                <div className="grid gap-4 2xl:grid-cols-2">
                  {pools.map((p) => {
                    const wp = ranParams?.workloads.find((w) => w.workload === p.workload);
                    return (
                      <Panel
                        key={p.workload}
                        title={<WorkloadTitle workload={p.workload} label={`${p.label} output token demand`} hw={p.hardware.name.split(" (")[0]} />}
                        subtitle={`Output tok/s at ${fmtInt(wp?.demand_scale ?? 1)}× trace scale · capacity = ${fmtInt(p.summary.total_units)} ${p.unit}s × ${fmtInt(p.summary.tps_per_unit)} tok/s × ${wp?.utilization_cap}% cap`}
                        right={
                          <Legend
                            items={[
                              { label: "Forecast", color: WORKLOAD_COLOR[p.workload] },
                              { label: "Max capacity", color: "var(--reference)", dashed: true },
                            ]}
                          />
                        }
                      >
                        <DemandChart pool={p} />
                      </Panel>
                    );
                  })}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h2 className="text-sm font-semibold text-ink">Forecast models</h2>
                  <div className="flex items-center gap-3">
                    {retrainError && <span className="text-xs text-critical">{retrainError}</span>}
                    <button
                      onClick={retrain}
                      disabled={retraining}
                      className="flex items-center gap-2 rounded-md border border-line-strong px-3 py-1.5 text-xs text-ink-2 transition hover:text-ink disabled:cursor-wait disabled:opacity-70"
                    >
                      {retraining && <span className="h-3 w-3 animate-spin rounded-full border-2 border-line-strong border-t-accent" />}
                      {retraining ? "Retraining both models…" : "↻ Retrain forecasts"}
                    </button>
                  </div>
                </div>
                <div className="grid gap-4 xl:grid-cols-2">
                  {pools.map((p) => (
                    <ForecastCard key={p.workload} pool={p} />
                  ))}
                </div>
              </>
            )}

            {result && tab === "fleet" && (
              <div className="grid gap-4 2xl:grid-cols-2">
                {pools.map((p) => (
                  <Panel
                    key={p.workload}
                    title={<WorkloadTitle workload={p.workload} label={`${p.label} fleet`} hw={p.hardware.name.split(" (")[0]} />}
                    subtitle={`${p.unit}s per state · peak ${fmtInt(p.summary.peak_active)} of ${fmtInt(p.summary.total_units)} active · avg utilization ${fmtNum(p.summary.avg_utilization_pct, 1)}%`}
                    right={<Legend items={FLEET_STATES.map((f) => ({ label: f.label, color: f.color }))} />}
                  >
                    <FleetChart pool={p} />
                  </Panel>
                ))}
              </div>
            )}

            {result && fac && tab === "power" && (
              <>
                <div className="grid gap-4 xl:grid-cols-2">
                  <Panel
                    title="Facility power draw by workload"
                    subtitle={`MW incl. PUE ${ranParams?.pue} · peak ${fmtNum(fac.summary.peak_power_mw)} MW`}
                    right={
                      <Legend
                        items={[
                          ...pools.map((p) => ({ label: p.label, color: WORKLOAD_COLOR[p.workload] })),
                          ...(fac.summary.max_mw != null ? [{ label: "Facility cap", color: "var(--reference)", dashed: true }] : []),
                        ]}
                      />
                    }
                  >
                    <FacilityPowerChart rows={fac.schedule} pools={pools} maxMw={fac.summary.max_mw} />
                  </Panel>
                  <Panel
                    title="Hourly utility cost by workload"
                    subtitle={`USD at $${ranParams?.electricity_rate}/kWh · total ${fmtUsd(fac.summary.total_cost_usd)}`}
                    right={<Legend items={pools.map((p) => ({ label: p.label, color: WORKLOAD_COLOR[p.workload] }))} />}
                  >
                    <FacilityCostChart rows={fac.schedule} pools={pools} />
                  </Panel>
                </div>

                <div className="rounded-lg border border-line bg-surface">
                  <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                    <div className="flex flex-col gap-0.5 text-xs text-ink-2">
                      {pools.map((p) => (
                        <span key={p.workload}>
                          <span className="font-medium text-ink">{p.label}:</span> {fmtUsd(p.summary.total_cost_usd)} ·{" "}
                          {fmtNum(p.summary.total_energy_mwh, 0)} MWh · saves{" "}
                          <span className="text-good">{fmtUsd(p.summary.savings_vs_always_on_usd)}</span> vs. all {p.unit}s on
                        </span>
                      ))}
                      <span>
                        <span className="font-medium text-ink">Facility:</span> always-on {fmtUsd(fac.summary.baseline_always_on_cost_usd)} → optimized{" "}
                        {fmtUsd(fac.summary.total_cost_usd)}{" "}
                        <span className="text-good">
                          ({fmtNum((fac.summary.savings_vs_always_on_usd / fac.summary.baseline_always_on_cost_usd) * 100, 1)}% saved)
                        </span>
                      </span>
                    </div>
                    <div className="flex gap-2">
                      <button
                        onClick={() => setShowTable((v) => !v)}
                        className="rounded-md border border-line-strong px-3 py-1.5 text-xs text-ink-2 transition hover:text-ink"
                      >
                        {showTable ? "Hide table" : "View table"}
                      </button>
                      <button
                        onClick={exportCsv}
                        className="rounded-md bg-accent px-3 py-1.5 text-xs font-semibold text-white transition hover:brightness-110"
                      >
                        ⬇ Export CSV
                      </button>
                    </div>
                  </div>
                  {showTable && (
                    <div className="max-h-[420px] overflow-auto border-t border-line">
                      <table className="w-full text-xs tabular">
                        <thead className="sticky top-0 bg-surface-2 text-ink-3">
                          <tr>
                            <th className="px-3 py-2 text-left font-medium">Time</th>
                            {pools.map((p) => (
                              <th key={p.workload} colSpan={3} className="px-3 py-2 text-center font-medium">
                                {p.label} ({p.unit}s)
                              </th>
                            ))}
                            <th className="px-3 py-2 text-right font-medium">MW</th>
                            <th className="px-3 py-2 text-right font-medium">Cost</th>
                          </tr>
                          <tr className="text-[10px]">
                            <th />
                            {pools.map((p) => ["Demand", "Active", "Idle"].map((h) => (
                              <th key={p.workload + h} className="px-3 pb-1.5 text-right font-normal">
                                {h}
                              </th>
                            )))}
                            <th />
                            <th />
                          </tr>
                        </thead>
                        <tbody>
                          {fac.schedule.map((r, t) => (
                            <tr key={r.timestamp} className="border-t border-line text-ink-2 hover:bg-surface-2">
                              <td className="whitespace-nowrap px-3 py-1.5 text-left text-ink">{fmtTime(r.timestamp)}</td>
                              {pools.map((p) => {
                                const row = p.schedule[t];
                                return [
                                  <td key="d" className="px-3 py-1.5 text-right">{fmtCompact(row.demand_tps)}</td>,
                                  <td key="a" className={`px-3 py-1.5 text-right ${row.unserved_tps > 0 ? "text-critical" : ""}`}>{fmtInt(row.active)}</td>,
                                  <td key="i" className="px-3 py-1.5 text-right">{fmtInt(row.idle)}</td>,
                                ];
                              })}
                              <td className="px-3 py-1.5 text-right">{fmtNum(r.power_mw, 2)}</td>
                              <td className="px-3 py-1.5 text-right">{fmtUsd(r.cost_usd)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
