import type { OptimizeResponse } from "@/lib/api";
import { WORKLOAD_COLOR } from "@/lib/api";
import { fmtCompact, fmtInt, fmtNum, fmtUsd } from "@/lib/format";

type Row = { color: string; label: string; value: string; warn?: boolean };

function Tile({ label, value, rows, sub }: { label: string; value?: string; rows?: Row[]; sub?: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3.5">
      <div className="text-[11px] font-medium uppercase tracking-wider text-ink-3">{label}</div>
      {value && <div className="mt-1 text-2xl font-semibold tracking-tight text-ink">{value}</div>}
      {rows && (
        <div className={`flex flex-col gap-1 ${value ? "mt-1.5" : "mt-2"}`}>
          {rows.map((r) => (
            <div key={r.label} className="flex items-center justify-between gap-3 text-sm">
              <span className="flex items-center gap-1.5 text-ink-2">
                <span className="h-2 w-2 rounded-full" style={{ background: r.color }} />
                {r.label}
              </span>
              <span className={`font-semibold tabular ${r.warn ? "text-critical" : "text-ink"}`}>{r.value}</span>
            </div>
          ))}
        </div>
      )}
      {sub && <div className="mt-1 text-xs text-ink-2">{sub}</div>}
    </div>
  );
}

export default function KpiStrip({ result }: { result: OptimizeResponse | null }) {
  const dash = "—";
  if (!result) {
    return (
      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {["Peak output demand", "Peak active units", "Total energy", "Est. power cost"].map((l) => (
          <Tile key={l} label={l} value={dash} />
        ))}
      </div>
    );
  }
  const f = result.facility.summary;
  const unserved = result.pools.filter((p) => p.summary.unserved_hours > 0);
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Tile
        label="Peak output demand"
        rows={result.pools.map((p) => ({
          color: WORKLOAD_COLOR[p.workload],
          label: p.label,
          value: `${fmtCompact(p.summary.peak_demand_tps)} tok/s`,
        }))}
      />
      <Tile
        label="Peak active units"
        rows={result.pools.map((p) => ({
          color: WORKLOAD_COLOR[p.workload],
          label: p.label,
          value: `${fmtInt(p.summary.peak_active)} / ${fmtInt(p.summary.total_units)} ${p.unit}s`,
          warn: p.summary.unserved_hours > 0,
        }))}
        sub={
          unserved.length > 0 ? (
            <span className="text-critical">
              ▲ {unserved.map((p) => `${p.label}: ${p.summary.unserved_hours}h short`).join(" · ")}
            </span>
          ) : undefined
        }
      />
      <Tile
        label="Total energy"
        value={`${fmtInt(f.total_energy_mwh)} MWh`}
        sub={
          <>
            Peak {fmtNum(f.peak_power_mw)} MW
            {f.max_mw != null && (
              <span className={f.hours_at_cap > 0 ? "text-warning" : ""}>
                {" "}· cap {fmtNum(f.max_mw, 0)} MW{f.hours_at_cap > 0 ? ` (${f.hours_at_cap}h at cap)` : ""}
              </span>
            )}
          </>
        }
      />
      <Tile
        label="Est. power cost"
        value={fmtUsd(f.total_cost_usd)}
        sub={
          <span>
            <span className="text-good">▼ {fmtUsd(f.savings_vs_always_on_usd)}</span> vs. always-on · {fmtInt(f.horizon_hours)}h
          </span>
        }
      />
    </div>
  );
}
