"use client";

import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type TooltipProps,
} from "recharts";
import type { PoolResult, PoolRow } from "@/lib/api";
import { WORKLOAD_COLOR } from "@/lib/api";
import { fmtCompact, fmtInt, fmtNum, fmtTick, fmtTime, fmtUsd, fmtUsdCompact, timeTicks } from "@/lib/format";

const AXIS = { stroke: "var(--axis)", tick: { fill: "var(--text-secondary)", fontSize: 11 }, tickLine: false };
const GRID = <CartesianGrid stroke="var(--grid)" vertical={false} />;
const CURSOR = { stroke: "var(--text-muted)", strokeWidth: 1, strokeDasharray: "3 3" };
const MARGIN = { top: 12, right: 16, bottom: 4, left: 4 };

/** Round up to 1/1.2/1.5/2/2.5/3/4/5/6/8 × 10^k so the top tick is a clean number. */
function niceCeil(n: number): number {
  if (n <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(n));
  return ([1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((m) => m * p >= n) ?? 10) * p;
}

type Series<R> = { key: keyof R & string; label: string; color: string; fmt: (n: number) => string };

function makeTooltip<R extends { timestamp: string }>(series: Series<R>[], extra?: (row: R) => React.ReactNode) {
  return function ChartTooltip({ active, payload }: TooltipProps<number, string>) {
    if (!active || !payload?.length) return null;
    const row = payload[0].payload as R;
    return (
      <div className="min-w-48 rounded-md border border-line-strong bg-surface px-3 py-2 text-xs shadow-xl">
        <div className="mb-1.5 font-medium text-ink">{fmtTime(row.timestamp)}</div>
        {series.map((s) => (
          <div key={s.key} className="flex items-center justify-between gap-4 py-0.5">
            <span className="flex items-center gap-1.5 text-ink-2">
              <span className="h-2 w-2 rounded-sm" style={{ background: s.color }} />
              {s.label}
            </span>
            <span className="font-medium tabular text-ink">{s.fmt(row[s.key] as unknown as number)}</span>
          </div>
        ))}
        {extra?.(row)}
      </div>
    );
  };
}

export function Legend({ items }: { items: { label: string; color: string; dashed?: boolean }[] }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-2">
      {items.map((i) => (
        <span key={i.label} className="flex items-center gap-1.5">
          {i.dashed ? (
            <span className="w-4 border-t-2 border-dashed" style={{ borderColor: i.color }} />
          ) : (
            <span className="h-2.5 w-2.5 rounded-sm" style={{ background: i.color }} />
          )}
          {i.label}
        </span>
      ))}
    </div>
  );
}

/* ---------- Tab 1: one workload's demand vs its fleet capacity ---------- */

export function DemandChart({ pool }: { pool: PoolResult }) {
  const rows = pool.schedule;
  const color = WORKLOAD_COLOR[pool.workload];
  const capacity = pool.summary.max_capacity_tps;
  const gid = `demandFill-${pool.workload}`;
  const yMax = niceCeil(Math.max(capacity, ...rows.map((r) => r.demand_tps)) * 1.05);
  const Tip = makeTooltip<PoolRow>(
    [{ key: "demand_tps", label: "Forecast output demand", color, fmt: (n) => `${fmtCompact(n)} tok/s` }],
    (r) => (
      <>
        <div className="flex justify-between gap-4 py-0.5 text-ink-2">
          <span>Active {pool.unit}s</span>
          <span className="tabular text-ink">{fmtInt(r.active)}</span>
        </div>
        <div className="flex justify-between gap-4 py-0.5 text-ink-2">
          <span>Fleet capacity</span>
          <span className="tabular text-ink">{fmtCompact(capacity)} tok/s</span>
        </div>
        {r.unserved_tps > 0 && <div className="mt-1 text-critical">▲ Unserved {fmtCompact(r.unserved_tps)} tok/s</div>}
      </>
    ),
  );
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={rows} margin={MARGIN}>
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.28} />
            <stop offset="100%" stopColor={color} stopOpacity={0.02} />
          </linearGradient>
        </defs>
        {GRID}
        <XAxis dataKey="timestamp" ticks={timeTicks(rows)} tickFormatter={fmtTick} {...AXIS} />
        <YAxis tickFormatter={fmtCompact} domain={[0, yMax]} width={52} {...AXIS} axisLine={false} />
        <Tooltip content={<Tip />} cursor={CURSOR} />
        <Area
          type="monotone"
          dataKey="demand_tps"
          stroke={color}
          strokeWidth={2}
          fill={`url(#${gid})`}
          activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--surface)" }}
          isAnimationActive={false}
        />
        <ReferenceLine
          y={capacity}
          stroke="var(--reference)"
          strokeDasharray="6 4"
          strokeWidth={1.5}
          label={{ value: `Max capacity ${fmtCompact(capacity)}`, position: "insideTopRight", fill: "var(--text-secondary)", fontSize: 11 }}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
}

/* ---------- Tab 2: one workload's fleet states (stacked) ---------- */

export const FLEET_STATES = [
  { key: "active" as const, label: "Active", color: "var(--series-active)" },
  { key: "idle" as const, label: "Idle (warm)", color: "var(--series-idle)" },
  { key: "off" as const, label: "Off / standby", color: "var(--series-off)" },
];

export function FleetChart({ pool }: { pool: PoolResult }) {
  const rows = pool.schedule;
  const Tip = makeTooltip<PoolRow>(FLEET_STATES.map((f) => ({ ...f, fmt: fmtInt })));
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={rows} margin={MARGIN}>
        {GRID}
        <XAxis dataKey="timestamp" ticks={timeTicks(rows)} tickFormatter={fmtTick} {...AXIS} />
        <YAxis tickFormatter={fmtCompact} domain={[0, pool.summary.total_units]} width={52} {...AXIS} axisLine={false} />
        <Tooltip content={<Tip />} cursor={CURSOR} />
        {FLEET_STATES.map((s) => (
          <Area
            key={s.key}
            type="stepAfter"
            dataKey={s.key}
            stackId="fleet"
            stroke="var(--surface)"
            strokeWidth={1.5}
            fill={s.color}
            fillOpacity={0.92}
            isAnimationActive={false}
          />
        ))}
      </AreaChart>
    </ResponsiveContainer>
  );
}

/* ---------- Tab 3: datacenter power + cost ---------- */

type PowerRow = PoolRow & { baseline_mw: number; avoided_mw: number };

/** Actual power draw, with the gap up to "every unit on all day" shaded as power avoided. */
export function PowerChart({ pool, maxMw }: { pool: PoolResult; maxMw: number | null }) {
  const baseline = pool.summary.baseline_power_mw;
  const rows: PowerRow[] = pool.schedule.map((r) => ({
    ...r,
    baseline_mw: baseline,
    avoided_mw: Math.max(baseline - r.power_mw, 0),
  }));
  const color = WORKLOAD_COLOR[pool.workload];
  const Tip = makeTooltip<PowerRow>(
    [
      { key: "power_mw", label: "Power draw", color, fmt: (n) => `${fmtNum(n, 2)} MW` },
      { key: "avoided_mw", label: "Avoided vs. all on", color: "var(--text-muted)", fmt: (n) => `${fmtNum(n, 2)} MW` },
    ],
    (r) =>
      maxMw != null ? (
        <div className="mt-1 flex justify-between gap-4 border-t border-line pt-1 text-ink-2">
          <span>Headroom to cap</span>
          <span className="font-medium tabular text-ink">{fmtNum(maxMw - r.power_mw, 2)} MW</span>
        </div>
      ) : null,
  );
  const yMax = niceCeil(Math.max(maxMw ?? 0, baseline, ...rows.map((r) => r.power_mw)) * 1.08);
  const gid = `powerFill-${pool.workload}`;
  const hid = `avoidedHatch-${pool.workload}`;
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={rows} margin={MARGIN}>
        <defs>
          <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.35} />
            <stop offset="100%" stopColor={color} stopOpacity={0.04} />
          </linearGradient>
          <pattern id={hid} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <line x1="0" y1="0" x2="0" y2="6" stroke="var(--text-secondary)" strokeWidth="2" strokeOpacity="0.5" />
          </pattern>
        </defs>
        {GRID}
        <XAxis dataKey="timestamp" ticks={timeTicks(rows)} tickFormatter={fmtTick} {...AXIS} />
        <YAxis
          tickFormatter={(n) => fmtNum(n, yMax < 10 ? 1 : 0)}
          domain={[0, yMax]}
          ticks={[0, 1, 2, 3, 4, 5].map((k) => (yMax * k) / 5)}
          width={44}
          {...AXIS}
          axisLine={false}
        />
        <Tooltip content={<Tip />} cursor={CURSOR} />
        <Area
          type="stepAfter"
          dataKey="power_mw"
          stackId="p"
          stroke={color}
          strokeWidth={2}
          fill={`url(#${gid})`}
          activeDot={{ r: 4, stroke: "var(--surface)", strokeWidth: 2 }}
          isAnimationActive={false}
        />
        <Area
          type="stepAfter"
          dataKey="avoided_mw"
          stackId="p"
          stroke="none"
          fill={`url(#${hid})`}
          activeDot={false}
          isAnimationActive={false}
        />
        <ReferenceLine
          y={baseline}
          stroke="var(--text-secondary)"
          strokeDasharray="2 3"
          strokeWidth={1.5}
          label={{ value: `Every ${pool.unit} on · ${fmtNum(baseline, 0)} MW`, position: "insideTopLeft", fill: "var(--text-secondary)", fontSize: 11 }}
        />
        {maxMw != null && (
          <ReferenceLine
            y={maxMw}
            stroke="var(--reference)"
            strokeDasharray="6 4"
            strokeWidth={1.5}
            label={{ value: `Facility cap ${fmtNum(maxMw, 0)} MW`, position: "insideTopRight", fill: "var(--text-secondary)", fontSize: 11 }}
          />
        )}
      </AreaChart>
    </ResponsiveContainer>
  );
}

export function CostChart({ pool }: { pool: PoolResult }) {
  const rows = pool.schedule;
  const color = WORKLOAD_COLOR[pool.workload];
  const Tip = makeTooltip<PoolRow>([{ key: "cost_usd", label: "Utility cost", color, fmt: fmtUsd }]);
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={rows} margin={MARGIN} barCategoryGap={2}>
        {GRID}
        <XAxis dataKey="timestamp" ticks={timeTicks(rows)} tickFormatter={fmtTick} {...AXIS} />
        <YAxis tickFormatter={fmtUsdCompact} width={48} {...AXIS} axisLine={false} />
        <Tooltip content={<Tip />} cursor={{ fill: "var(--grid)", opacity: 0.6 }} />
        <Bar dataKey="cost_usd" fill={color} radius={[2, 2, 0, 0]} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
  );
}
