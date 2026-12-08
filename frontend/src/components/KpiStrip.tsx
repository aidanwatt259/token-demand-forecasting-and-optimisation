import type { OptimizeResponse } from "@/lib/api";
import { fmtCompact, fmtInt, fmtNum, fmtUsd } from "@/lib/format";

function Tile({ label, value, sub, warn }: { label: string; value: string; sub?: React.ReactNode; warn?: boolean }) {
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3.5">
      <div className="text-[11px] font-medium uppercase tracking-wider text-ink-3">{label}</div>
      <div className={`mt-1 text-2xl font-semibold tracking-tight tabular ${warn ? "text-critical" : "text-ink"}`}>{value}</div>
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
  const p = result.pool;
  const s = p.summary;
  const f = result.facility.summary;
  const short = s.unserved_hours > 0;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Tile
        label="Peak output demand"
        value={`${fmtCompact(s.peak_demand_tps)} tok/s`}
        sub={`${p.label} · max capacity ${fmtCompact(s.max_capacity_tps)} tok/s`}
      />
      <Tile
        label={`Peak active ${p.unit}s`}
        value={`${fmtInt(s.peak_active)} / ${fmtInt(s.total_units)}`}
        warn={short}
        sub={
          short ? (
            <span className="text-critical">▲ demand exceeds capacity for {s.unserved_hours}h</span>
          ) : (
            `avg utilization ${fmtNum(s.avg_utilization_pct, 1)}%`
          )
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
