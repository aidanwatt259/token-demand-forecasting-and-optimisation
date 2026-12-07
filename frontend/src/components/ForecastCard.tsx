"use client";

import type { ForecastRun, PoolResult } from "@/lib/api";
import { WORKLOAD_COLOR } from "@/lib/api";
import { fmtNum, fmtTime } from "@/lib/format";

function Stat({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: "good" | "warn" }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wider text-ink-3">{label}</div>
      <div
        className={`mt-0.5 text-base font-semibold tabular ${tone === "good" ? "text-good" : tone === "warn" ? "text-warning" : "text-ink"}`}
      >
        {value}
      </div>
      {sub && <div className="text-[11px] text-ink-3">{sub}</div>}
    </div>
  );
}

const ago = (iso: string) => {
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const h = Math.round(mins / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} d ago`;
};

function maseTone(run: ForecastRun): { tone: "good" | "warn"; sub: string } {
  const m = run.metrics.mase_vs_repeat_day;
  if (m == null) return { tone: "warn", sub: "n/a" };
  if (m < 0.9) return { tone: "good", sub: "beats seasonal naive" };
  if (m < 1) return { tone: "warn", sub: "only marginally beats naive" };
  return { tone: "warn", sub: "worse than seasonal naive" };
}

export default function ForecastCard({ pool }: { pool: PoolResult }) {
  const run = pool.forecast_run;
  const m = run?.metrics;
  const mase = run ? maseTone(run) : null;
  return (
    <section className="rounded-lg border border-line bg-surface px-4 py-3.5">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
        <span className="h-2.5 w-2.5 rounded-full" style={{ background: WORKLOAD_COLOR[pool.workload] }} />
        {pool.label} forecast model
      </h2>
      <p className="mt-0.5 text-xs text-ink-3">
        {run
          ? `LightGBM · ${run.n_train_hours.toLocaleString()} h of “${run.model_filter}” traffic · output share ${fmtNum(run.output_share * 100, 1)}% · run ${ago(run.created_at)}`
          : "No forecast in Neon yet (or database unreachable) — showing synthetic demand."}
      </p>

      {run && m && mase && (
        <>
          <div className="mt-3 grid grid-cols-2 gap-4 border-t border-line pt-3 sm:grid-cols-4">
            <Stat
              label="MASE vs repeat-day"
              value={m.mase_vs_repeat_day != null ? fmtNum(m.mase_vs_repeat_day, 2) : "—"}
              sub={mase.sub}
              tone={mase.tone}
            />
            <Stat label="Daily peak error" value={`${fmtNum(m.cycle_peak_err_pct, 0)}%`} sub={`naive ${fmtNum(m.naive_cycle_peak_err_pct, 0)}%`} />
            <Stat label="Peak hour hit" value={`${fmtNum(m.peak_hour_hit_pct, 0)}%`} sub={`±1 h · naive ${fmtNum(m.naive_peak_hour_hit_pct, 0)}%`} />
            <Stat
              label="Bias"
              value={`${m.bias_pct > 0 ? "+" : ""}${fmtNum(m.bias_pct, 0)}%`}
              sub={m.bias_pct < -20 ? "under-forecasts (log median)" : m.bias_pct > 20 ? "over-forecasts" : "mean vs actual"}
              tone={Math.abs(m.bias_pct) > 20 ? "warn" : undefined}
            />
          </div>
          <p className="mt-2 text-[11px] text-ink-3">
            Backtest: {m.backtest_days} rolling next-day forecasts on burst-capped actuals · history ends {fmtTime(run.train_end)}.
          </p>
        </>
      )}
    </section>
  );
}
