"use client";

import type { AppConfig, HardwareId, OptimizeParams, WorkloadParams } from "@/lib/api";
import { WORKLOAD_COLOR } from "@/lib/api";
import { fmtInt } from "@/lib/format";

interface Props {
  config: AppConfig;
  params: OptimizeParams;
  onChange: (p: OptimizeParams) => void;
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

function Spec({ label, value, assumed, source }: { label: string; value: string; assumed?: boolean; source?: string }) {
  return (
    <div title={source}>
      <dt className="text-ink-3">{label}</dt>
      <dd className="font-medium tabular text-ink">
        {value}
        {assumed && <span className="ml-1 rounded bg-warning/15 px-1 text-[10px] font-normal text-warning">assumed</span>}
      </dd>
    </div>
  );
}

function WorkloadSection({
  config,
  wp,
  onChange,
}: {
  config: AppConfig;
  wp: WorkloadParams;
  onChange: (w: WorkloadParams) => void;
}) {
  const meta = config.workloads.find((w) => w.id === wp.workload)!;
  const hw = config.hardware.find((h) => h.id === wp.hardware_type) ?? config.hardware[0];
  const set = <K extends keyof WorkloadParams>(k: K, v: WorkloadParams[K]) => onChange({ ...wp, [k]: v });
  const tps = hw.throughput[wp.workload];
  const isAssumed = (f: string) => hw.assumed.includes(f);

  return (
    <details open className="group rounded-lg border border-line bg-surface-2/40">
      <summary className="flex cursor-pointer list-none items-center justify-between px-3 py-2.5">
        <span className="flex items-center gap-2">
          <span className="h-2.5 w-2.5 rounded-full" style={{ background: WORKLOAD_COLOR[wp.workload] }} />
          <span className="text-sm font-semibold text-ink">{meta.label}</span>
          <span className="text-[11px] text-ink-3">“{meta.model_filter}” stream</span>
        </span>
        <span className="text-ink-3 transition group-open:rotate-90">›</span>
      </summary>

      <div className="flex flex-col gap-4 border-t border-line px-3 pb-4 pt-3">
        <Field label="Hardware">
          <select
            className={inputCls}
            value={wp.hardware_type}
            onChange={(e) => set("hardware_type", e.target.value as HardwareId)}
          >
            {config.hardware.map((h) => (
              <option key={h.id} value={h.id} disabled={h.throughput[wp.workload] == null}>
                {h.name}
                {h.throughput[wp.workload] == null ? " — no published figure" : ""}
              </option>
            ))}
          </select>
        </Field>

        <div className="rounded-md border border-line bg-surface p-3">
          <div className="mb-2 text-[11px] font-medium uppercase tracking-wider text-ink-3">Per-{hw.unit} profile</div>
          <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-xs">
            <Spec label="Active" value={`${hw.active_kw} kW`} assumed={isAssumed("active_kw")} source={hw.sources.active_kw} />
            <Spec label="Idle" value={`${hw.idle_kw} kW`} assumed={isAssumed("idle_kw")} source={hw.sources.idle_kw} />
            <Spec label="Off / standby" value={`${hw.off_kw} kW`} assumed={isAssumed("off_kw")} source={hw.sources.off_kw} />
            <Spec
              label={`${meta.label} output`}
              value={tps != null ? `${fmtInt(tps)} tok/s` : "n/a"}
              source={hw.sources[`throughput.${wp.workload}`]}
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
            step={1}
            required
            value={wp.total_units}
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
            value={wp.demand_scale}
            onChange={(e) => set("demand_scale", Number(e.target.value))}
          />
        </Field>

        <Field label="Utilization cap" hint={`${wp.utilization_cap}%`}>
          <input
            className="w-full"
            type="range"
            min={50}
            max={100}
            step={1}
            value={wp.utilization_cap}
            onChange={(e) => set("utilization_cap", Number(e.target.value))}
          />
        </Field>

        <Field label="Warm idle buffer" hint={`${wp.warm_buffer_pct}% of active`}>
          <input
            className="w-full"
            type="range"
            min={0}
            max={25}
            step={1}
            value={wp.warm_buffer_pct}
            onChange={(e) => set("warm_buffer_pct", Number(e.target.value))}
          />
        </Field>
      </div>
    </details>
  );
}

export default function Sidebar({ config, params, onChange, onRun, loading, dirty }: Props) {
  const set = <K extends keyof OptimizeParams>(k: K, v: OptimizeParams[K]) => onChange({ ...params, [k]: v });
  const setWorkload = (idx: number, w: WorkloadParams) =>
    onChange({ ...params, workloads: params.workloads.map((x, i) => (i === idx ? w : x)) });

  return (
    <aside className="flex w-full shrink-0 flex-col border-b border-line bg-surface lg:h-screen lg:w-[22rem] lg:border-b-0 lg:border-r">
      <div className="flex items-center gap-2.5 border-b border-line px-5 py-4">
        <div className="grid h-7 w-7 place-items-center rounded-md bg-accent text-sm font-bold text-white">⚡</div>
        <div>
          <div className="text-sm font-semibold leading-tight">Fleet Dispatch</div>
          <div className="text-[11px] text-ink-3">Facility controls</div>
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

        <section className="flex flex-col gap-3">
          <SectionTitle>Workloads</SectionTitle>
          {params.workloads.map((wp, i) => (
            <WorkloadSection key={wp.workload} config={config} wp={wp} onChange={(w) => setWorkload(i, w)} />
          ))}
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
