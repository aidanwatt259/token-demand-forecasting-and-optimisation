import type { OptimizeResponse } from "./api";

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const int = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export const fmtCompact = (n: number) => compact.format(n);
export const fmtInt = (n: number) => int.format(n);
export const fmtUsd = (n: number) => usd0.format(n);
export const fmtUsdCompact = (n: number) => `$${compact.format(n)}`;
export const fmtNum = (n: number, digits = 1) =>
  n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });

const tickFmt = new Intl.DateTimeFormat("en-US", { weekday: "short", hour: "2-digit", hourCycle: "h23" });
const fullFmt = new Intl.DateTimeFormat("en-US", {
  weekday: "short",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

// Timestamps from the API are naive (no TZ) ISO strings, which JS parses as local
// time, so the facility clock is displayed as-is without a timezone shift.
const parse = (iso: string) => new Date(iso);
export const fmtTick = (iso: string) => {
  const d = parse(iso);
  return d.getHours() === 0 ? tickFmt.format(d).split(",")[0] : `${String(d.getHours()).padStart(2, "0")}:00`;
};
export const fmtTime = (iso: string) => fullFmt.format(parse(iso));

/** One tick per day for multi-day horizons, every 3 hours for a single day. */
export function timeTicks(rows: { timestamp: string }[]): string[] {
  const midnights = rows.filter((r) => parse(r.timestamp).getHours() === 0).map((r) => r.timestamp);
  if (midnights.length >= 2) return midnights;
  const step = rows.length <= 36 ? 3 : Math.max(1, Math.floor(rows.length / 7));
  return rows.filter((_, i) => i % step === 0).map((r) => r.timestamp);
}

/** Long format: one row per (timestamp, workload), plus facility totals. */
export function resultToCsv(res: OptimizeResponse): string {
  const header = [
    "timestamp", "workload", "hardware", "unit", "demand_output_tps", "active", "idle", "off",
    "served_capacity_tps", "unserved_tps", "utilization_pct", "power_mw", "energy_mwh", "cost_usd",
  ];
  const lines = [header.join(",")];
  for (const p of res.pools) {
    for (const r of p.schedule) {
      lines.push([
        r.timestamp, p.workload, p.hardware.id, p.unit, r.demand_tps, r.active, r.idle, r.off,
        r.served_capacity_tps, r.unserved_tps, r.utilization_pct, r.power_mw, r.energy_mwh, r.cost_usd,
      ].join(","));
    }
  }
  const dt = res.facility.summary.interval_hours;
  for (const r of res.facility.schedule) {
    lines.push([r.timestamp, "facility", "", "", "", "", "", "", "", "", "", r.power_mw, (r.power_mw * dt).toFixed(4), r.cost_usd].join(","));
  }
  return lines.join("\n");
}
