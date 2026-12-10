"use client";

import type { AppConfig, HardwareId, OptimizeParams, WorkloadId } from "@/lib/api";
import { withPairingDefaults } from "@/lib/api";
import { fmtInt } from "@/lib/format";

interface Props {
  config: AppConfig;
  params: OptimizeParams;
  onChange: (p: OptimizeParams) => void;
  /** Switch the model stream; resets fleet size and demand scale, then re-runs. */
  onSwitchWorkload: (w: WorkloadId) => void;
  onRun: () => void;
  loading: boolean;
  dirty: boolean;
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <span className="text-[11px] font-medium uppercase tracking-wider text-ink-2">{label}</span>
        {hint && <span className="text-right text-[11px] text-ink-3">{hint}</span>}
      </div>
      {children}
    </label>
  );
}

const inputCls =
  "w-full rounded-md border border-line-strong bg-surface-2 px-3 py-2 text-sm text-ink tabular outline-none transition focus:border-accent focus:ring-2 focus:ring-accent/30";

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <h3 className="text-xs font-semibold uppercase tracking-wider text-ink">{children}</h3>;
}

function Spec({ label, value, badge, source }: { label: string; value: string; badge?: "assumed" | "estimated"; source?: string }) {
  return (
    <div title={source}>
      <dt className="text-ink-3">{label}</dt>
      <dd className="font-medium tabular text-ink">
        {value}
        {badge && <span className="ml-1 rounded bg-warning/15 px-1 text-[10px] font-normal text-warning">{badge}</span>}
      </dd>
    </div>
  );
}

export default function Sidebar({ config, params, onChange, onSwitchWorkload, onRun, loading, dirty }: Props) {
  const set = <K extends keyof OptimizeParams>(k: K, v: OptimizeParams[K]) => onChange({ ...params, [k]: v });
  const meta = config.workloads.find((w) => w.id === params.workload)!;
  const hw = config.hardware.find((h) => h.id === params.hardware_type) ?? config.hardware[0];
  const tps = hw.throughput[params.workload];
  const isAssumed = (f: string) => hw.assumed.includes(f);

  return (
    <aside className="flex w-full shrink-0 flex-col border-b border-line bg-surface lg:h-screen lg:w-[22rem] lg:border-b-0 lg:border-r">
      <div className="flex items-center gap-2.5 border-b border-line px-5 py-4">
        {/* eslint-disable-next-line @next/next/no-img-element -- static export, no image optimizer */}
        <img src="/dcra-mark.png" alt="DCRA logo" width={32} height={32} className="h-8 w-8 shrink-0" />
        <div>
          <div className="text-base font-bold leading-tight tracking-wide">DCRA</div>
          <div className="text-[11px] text-ink-3">Data Center Rack Analyzer</div>
        </div>
      </div>

      <form
        className="flex flex-1 flex-col gap-5 overflow-y-auto px-5 py-5"
        onSubmit={(e) => {
          e.preventDefault();
          onRun();
        }}
      >
        <section className="flex flex-col gap-4">
          <SectionTitle>Model stream</SectionTitle>
          <div role="radiogroup" aria-label="Model stream" className="grid grid-cols-2 gap-1 rounded-lg border border-line bg-surface-2 p-1">
            {config.workloads.map((w) => {
              const on = w.id === params.workload;
              const supported = hw.throughput[w.id] != null;
              return (
                <button
                  key={w.id}
                  type="button"
                  role="radio"
                  aria-checked={on}
                  disabled={loading || !supported}
                  aria-label={w.label}
                  title={supported ? undefined : `No ${w.label} figure for ${hw.name}`}
                  onClick={() => !on && onSwitchWorkload(w.id)}
                  className={`rounded-md px-3 py-2 text-sm font-semibold transition disabled:cursor-not-allowed ${
                    on ? "bg-accent text-white shadow-sm" : "text-ink-2 hover:bg-surface hover:text-ink disabled:opacity-50"
                  }`}
                >
                  {w.label}
                </button>
              );
            })}
          </div>
          <p className="-mt-2 text-[11px] text-ink-3">Forecast from the “{meta.model_filter}” rows in Neon.</p>
        </section>

        <section className="flex flex-col gap-4">
          <SectionTitle>Datacenter</SectionTitle>
          <Field label="Hardware" hint="whole site">
            <select
              className={inputCls}
              value={params.hardware_type}
              onChange={(e) => onChange(withPairingDefaults(config, { ...params, hardware_type: e.target.value as HardwareId }))}
            >
              {config.hardware.map((h) => (
                <option key={h.id} value={h.id} disabled={h.throughput[params.workload] == null}>
                  {h.name}
                  {h.throughput[params.workload] == null ? " — no figure" : ""}
                </option>
              ))}
            </select>
          </Field>

          <div className="rounded-md border border-line bg-surface p-3">
            <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-ink-3">Per-{hw.unit} profile</div>
            <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-xs">
              <Spec label="Active" value={`${hw.active_kw} kW`} badge={isAssumed("active_kw") ? "assumed" : undefined} source={hw.sources.active_kw} />
              <Spec label="Idle" value={`${hw.idle_kw} kW`} badge={isAssumed("idle_kw") ? "assumed" : undefined} source={hw.sources.idle_kw} />
              <Spec label="Off / standby" value={`${hw.off_kw} kW`} badge={isAssumed("off_kw") ? "assumed" : undefined} source={hw.sources.off_kw} />
              <Spec
                label={`${meta.label} output`}
                value={tps != null ? `${fmtInt(tps)} tok/s` : "n/a"}
                badge={hw.estimated.includes(`throughput.${params.workload}`) ? "estimated" : undefined}
                source={hw.sources[`throughput.${params.workload}`]}
              />
            </dl>
            <p className="mt-2 text-[10px] leading-snug text-ink-3">
              {hw.gpus_per_unit} GPUs per {hw.unit}. Hover a value for its source.
            </p>
          </div>

          <Field label="Fleet size" hint={`${hw.unit}s`}>
            <input
              className={inputCls}
              type="number"
              min={1}
              max={500000}
              step={1}
              required
              value={params.total_units}
              onChange={(e) => set("total_units", Math.round(Number(e.target.value)))}
            />
          </Field>

          <Field label="Demand scale" hint="× forecast">
            <input
              className={inputCls}
              type="number"
              min={1}
              step={1}
              required
              value={params.demand_scale}
              onChange={(e) => set("demand_scale", Number(e.target.value))}
            />
          </Field>

          <Field label="Utilization cap" hint={`${params.utilization_cap}%`}>
            <input
              className="w-full"
              type="range"
              min={50}
              max={100}
              step={1}
              value={params.utilization_cap}
              onChange={(e) => set("utilization_cap", Number(e.target.value))}
            />
          </Field>

          <Field label="Warm idle buffer" hint={`${params.warm_buffer_pct}% of active`}>
            <input
              className="w-full"
              type="range"
              min={0}
              max={25}
              step={1}
              value={params.warm_buffer_pct}
              onChange={(e) => set("warm_buffer_pct", Number(e.target.value))}
            />
          </Field>
        </section>

        <section className="flex flex-col gap-4">
          <SectionTitle>Facility</SectionTitle>
          <Field label="Electricity rate" hint="$ / kWh">
            <input
              className={inputCls}
              type="number"
              min={0.01}
              max={5}
              step={0.01}
              required
              value={params.electricity_rate}
              onChange={(e) => set("electricity_rate", Number(e.target.value))}
            />
          </Field>
          <Field label="Facility PUE" hint="cooling overhead">
            <input
              className={inputCls}
              type="number"
              min={1}
              max={3}
              step={0.01}
              required
              value={params.pue}
              onChange={(e) => set("pue", Number(e.target.value))}
            />
          </Field>
          <Field label="Facility max power" hint="MW · optional">
            <input
              className={inputCls}
              type="number"
              min={0.1}
              step={0.1}
              placeholder="No cap"
              value={params.facility_max_mw ?? ""}
              onChange={(e) => set("facility_max_mw", e.target.value === "" ? null : Number(e.target.value))}
            />
          </Field>
        </section>

        <div className="sticky bottom-0 -mx-5 mt-auto border-t border-line bg-surface px-5 pb-1 pt-3">
          <button
            type="submit"
            disabled={loading}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-accent px-4 py-2.5 text-sm font-semibold text-white transition hover:brightness-110 disabled:cursor-wait disabled:opacity-70"
          >
            {loading ? (
              <>
                <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white" />
                Solving…
              </>
            ) : (
              "Run Optimization"
            )}
          </button>
          <p className="mt-1.5 h-4 text-center text-[11px] text-ink-3">
            {dirty && !loading ? "Parameters changed — re-run to update" : ""}
          </p>
        </div>
      </form>
    </aside>
  );
}
