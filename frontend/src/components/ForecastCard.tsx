"use client";

import type { PoolResult } from "@/lib/api";
import { WORKLOAD_COLOR } from "@/lib/api";
import { fmtNum } from "@/lib/format";

const ago = (iso: string) => {
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const h = Math.round(mins / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} d ago`;
};

export default function ForecastCard({ pool }: { pool: PoolResult }) {
  const run = pool.forecast_run;
  return (
    <section className="rounded-lg border border-line bg-surface px-4 py-3.5">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
        <span
          className="h-2.5 w-2.5 rounded-full"
          style={{ background: WORKLOAD_COLOR[pool.workload] }}
        />
        {pool.label} forecast model
      </h2>
      <p className="mt-0.5 text-xs text-ink-3">
        {run
          ? `${run.model} · ${run.n_train_hours.toLocaleString()} h of “${run.model_filter}” traffic · output share ${fmtNum(run.output_share * 100, 1)}% · run ${ago(run.created_at)}`
          : "No forecast in Neon yet (or database unreachable) — showing synthetic demand."}
      </p>
    </section>
  );
}
