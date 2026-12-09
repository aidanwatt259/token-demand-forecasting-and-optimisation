"""Multi-workload PuLP dispatch model.

Generalises the per-hour model in legacy/System_Optimizer_Model.ipynb to several
hardware pools (one per workload, e.g. GPT-3.5 on DGX H100, GPT-4 on GB200 NVL72)
solved over the whole horizon in one MILP. For pool p and hour t:

    decision vars   a, i, o  in Z, [0, N_p]     active / warm-idle / off units
                    u >= 0                       unserved output tok/s (slack)
                    s >= 0                       warm-buffer shortfall (slack)
    throughput      a * TPS_p * cap_p + u >= D_pt        (notebook "Throughput")
    fleet           a + i + o == N_p                     (notebook "Total_Nodes")
    warm buffer     i + s >= buffer_p * a
    ramp (opt.)     |a_t - a_{t-1}| <= R_p

    facility cap (optional, couples the pools):
                    PUE * sum_p (kW_a a + kW_i i + kW_o o) <= 1000 * MaxMW + e_t,  e_t >= 0

    minimise  sum $/kWh * PUE * dt * kW  +  penalties on u, s, e

Without a facility cap the pools are independent and the joint model separates
into one problem per pool. The slacks keep it feasible: if demand exceeds a fleet
or the power cap, the shortfall is reported instead of a solver failure.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import pulp

from .hardware import HardwareProfile

MIP_GAP = 1e-3  # 0.1% relative optimality gap: well below forecast error


@dataclass
class Pool:
    workload: str
    label: str
    hw: HardwareProfile
    tps_per_unit: float  # output tok/s per unit for this workload
    demand: np.ndarray  # output tok/s per period (already scaled)
    total_units: int
    utilization_cap: float  # 0-1
    warm_buffer: float = 0.05
    max_ramp_units: Optional[int] = None


@dataclass
class Facility:
    electricity_rate: float  # $/kWh
    pue: float = 1.0
    max_mw: Optional[float] = None
    time_limit_s: int = 30


def _solver(time_limit: int) -> pulp.LpSolver:
    # PuLP >= 3 no longer bundles CBC, so HiGHS (pip: highspy) is the default.
    # Falls back to CBC (what the notebook used) if installed on the system.
    for name in ("HiGHS", "PULP_CBC_CMD", "COIN_CMD", "HiGHS_CMD"):
        cls = getattr(pulp, name, None)
        if cls is None:
            continue
        try:
            s = cls(msg=False, timeLimit=time_limit, gapRel=MIP_GAP, warmStart=True)
            if s.available():
                return s
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("No MILP solver available to PuLP (pip install highspy, or install CBC)")


def _var_dict(model, name, idx, low=None, up=None, cat="Continuous"):
    """Version-safe variable factory (same idea as the notebook's make_var helper).

    PuLP >= 4 creates variables through the problem (`add_variable`); older
    releases use the `LpVariable` constructor.
    """
    if hasattr(model, "add_variable"):
        return {t: model.add_variable(f"{name}_{t}", lowBound=low, upBound=up, cat=cat) for t in idx}
    return {t: pulp.LpVariable(f"{name}_{t}", lowBound=low, upBound=up, cat=cat) for t in idx}


def _status_name(model, solve_result) -> str:
    """PuLP >= 4 returns an LpSolveStats object; older versions an int + LpStatus map."""
    status = getattr(solve_result, "status", None)
    if status is not None:
        return getattr(status, "name", str(status))
    legacy = getattr(pulp, "LpStatus", {})
    return legacy.get(getattr(model, "status", solve_result), str(solve_result))


def interval_hours(ts: pd.Series) -> float:
    if len(ts) < 2:
        return 1.0
    dt = pd.Series(ts).diff().dropna().median()
    return max(dt.total_seconds() / 3600.0, 1 / 60)


def optimize_facility(timestamps: pd.Series, pools: List[Pool], fac: Facility) -> Dict[str, Any]:
    T = len(timestamps)
    idx = range(T)
    dt_h = interval_hours(timestamps)
    kw_to_usd = fac.electricity_rate * fac.pue * dt_h

    m = pulp.LpProblem("Facility_Dispatch", pulp.LpMinimize)
    objective = []
    vars_by_pool = []
    greedy_kw = []  # per-pool greedy power, to warm-start the cap slack
    facility_kw = {t: [] for t in idx}

    for k, p in enumerate(pools):
        hw, N = p.hw, int(p.total_units)
        eff_tps = p.tps_per_unit * p.utilization_cap
        node_cost = hw["active_kw"] * kw_to_usd
        unserved_penalty = 1_000 * node_cost / eff_tps  # per output tok/s
        buffer_penalty = 10 * node_cost  # per unit short of warm buffer

        a = _var_dict(m, f"P{k}_Active", idx, 0, N, "Integer")
        i = _var_dict(m, f"P{k}_Idle", idx, 0, N, "Integer")
        o = _var_dict(m, f"P{k}_Off", idx, 0, N, "Integer")
        u = _var_dict(m, f"P{k}_Unserved", idx, 0)
        s = _var_dict(m, f"P{k}_BufShort", idx, 0)
        vars_by_pool.append((a, i, o))

        for t in idx:
            kw = hw["active_kw"] * a[t] + hw["idle_kw"] * i[t] + hw["off_kw"] * o[t]
            facility_kw[t].append(kw)
            objective += [kw_to_usd * kw, unserved_penalty * u[t], buffer_penalty * s[t]]
            m += a[t] * eff_tps + u[t] >= float(p.demand[t]), f"P{k}_Throughput_{t}"
            m += a[t] + i[t] + o[t] == N, f"P{k}_Total_{t}"
            m += i[t] + s[t] >= p.warm_buffer * a[t], f"P{k}_Warm_Buffer_{t}"
            if p.max_ramp_units is not None and t > 0:
                m += a[t] - a[t - 1] <= p.max_ramp_units, f"P{k}_Ramp_Up_{t}"
                m += a[t - 1] - a[t] <= p.max_ramp_units, f"P{k}_Ramp_Down_{t}"

        # Warm start from the greedy dispatch (optimal per pool without ramp/cap limits).
        g_a = np.minimum(np.ceil(p.demand / eff_tps), N).astype(int)
        g_i = np.minimum(np.ceil(g_a * p.warm_buffer), N - g_a).astype(int)
        for t in idx:
            ga, gi = int(g_a[t]), int(g_i[t])
            a[t].setInitialValue(ga)
            i[t].setInitialValue(gi)
            o[t].setInitialValue(N - ga - gi)
            u[t].setInitialValue(max(float(p.demand[t]) - ga * eff_tps, 0.0))
            s[t].setInitialValue(max(p.warm_buffer * ga - gi, 0.0))
        greedy_kw.append(g_a * hw["active_kw"] + g_i * hw["idle_kw"] + (N - g_a - g_i) * hw["off_kw"])

    excess = None
    if fac.max_mw is not None:
        cap_kw = fac.max_mw * 1000
        cap_penalty = 100_000 * fac.electricity_rate * fac.pue * dt_h  # per kW over cap: dominates everything
        excess = _var_dict(m, "CapExcess", idx, 0)
        greedy_total = np.sum(greedy_kw, axis=0) * fac.pue
        for t in idx:
            m += fac.pue * pulp.lpSum(facility_kw[t]) <= cap_kw + excess[t], f"Facility_Cap_{t}"
            excess[t].setInitialValue(max(float(greedy_total[t]) - cap_kw, 0.0))
            objective.append(cap_penalty * excess[t])

    m += pulp.lpSum(objective)

    t0 = time.perf_counter()
    result = m.solve(_solver(fac.time_limit_s))
    solve_ms = (time.perf_counter() - t0) * 1000
    status = _status_name(m, result)
    if vars_by_pool and vars_by_pool[0][0][0].varValue is None:
        raise RuntimeError(f"Solver returned status '{status}' with no solution")

    def val(v) -> float:
        return float(v.varValue or 0.0)

    ts_iso = [pd.Timestamp(x).isoformat() for x in timestamps]
    pool_out, pool_kw = [], []
    for p, (a, i, _o) in zip(pools, vars_by_pool):
        hw, N = p.hw, int(p.total_units)
        eff_tps = p.tps_per_unit * p.utilization_cap
        active = np.array([round(val(a[t])) for t in idx], dtype=int)
        idle = np.array([round(val(i[t])) for t in idx], dtype=int)
        off = N - active - idle
        served = active * eff_tps
        unserved = np.maximum(p.demand - served, 0.0)
        kw = (active * hw["active_kw"] + idle * hw["idle_kw"] + off * hw["off_kw"]) * fac.pue
        pool_kw.append(kw)
        energy_kwh = kw * dt_h
        cost = energy_kwh * fac.electricity_rate
        raw_cap = active * p.tps_per_unit
        util = np.divide(np.minimum(p.demand, served), raw_cap, out=np.zeros(T), where=raw_cap > 0)
        # "Without the optimizer": every unit in the fleet active for every hour.
        baseline_kw = N * hw["active_kw"] * fac.pue
        baseline_mwh = baseline_kw * dt_h * T / 1000
        baseline = baseline_mwh * 1000 * fac.electricity_rate

        pool_out.append(
            {
                "workload": p.workload,
                "label": p.label,
                "hardware": hw,
                "unit": hw["unit"],
                "schedule": [
                    {
                        "timestamp": ts_iso[t],
                        "demand_tps": float(p.demand[t]),
                        "active": int(active[t]),
                        "idle": int(idle[t]),
                        "off": int(off[t]),
                        "served_capacity_tps": float(served[t]),
                        "unserved_tps": float(unserved[t]),
                        "utilization_pct": round(float(util[t]) * 100, 2),
                        "power_mw": round(float(kw[t]) / 1000, 4),
                        "energy_mwh": round(float(energy_kwh[t]) / 1000, 4),
                        "cost_usd": round(float(cost[t]), 2),
                    }
                    for t in idx
                ],
                "summary": {
                    "peak_demand_tps": float(p.demand.max()) if T else 0.0,
                    "peak_active": int(active.max()) if T else 0,
                    "total_units": N,
                    "max_capacity_tps": float(N * eff_tps),
                    "tps_per_unit": p.tps_per_unit,
                    "total_energy_mwh": round(float(energy_kwh.sum()) / 1000, 3),
                    "total_cost_usd": round(float(cost.sum()), 2),
                    "baseline_always_on_cost_usd": round(baseline, 2),
                    "savings_vs_always_on_usd": round(baseline - float(cost.sum()), 2),
                    "savings_vs_always_on_pct": round((1 - float(cost.sum()) / baseline) * 100, 2) if baseline > 0 else 0.0,
                    "baseline_power_mw": round(baseline_kw / 1000, 4),
                    "baseline_energy_mwh": round(baseline_mwh, 3),
                    "peak_power_mw": round(float(kw.max()) / 1000, 3) if T else 0.0,
                    "avg_utilization_pct": round(float(util.mean()) * 100, 2) if T else 0.0,
                    "unserved_hours": int((unserved > 1e-6).sum()),
                    "unserved_share_pct": round(float(unserved.sum() / max(p.demand.sum(), 1e-9)) * 100, 3),
                },
            }
        )

    total_kw = np.sum(pool_kw, axis=0) if pool_kw else np.zeros(T)
    total_cost = sum(po["summary"]["total_cost_usd"] for po in pool_out)
    baseline_total = sum(po["summary"]["baseline_always_on_cost_usd"] for po in pool_out)
    baseline_mwh_total = sum(po["summary"]["baseline_energy_mwh"] for po in pool_out)
    cap_excess_kw = np.array([val(excess[t]) for t in idx]) if excess is not None else np.zeros(T)
    at_cap = (
        int((total_kw >= fac.max_mw * 1000 * 0.999).sum()) if fac.max_mw is not None else 0
    )

    return {
        "pools": pool_out,
        "facility": {
            "schedule": [
                {
                    "timestamp": ts_iso[t],
                    "power_mw": round(float(total_kw[t]) / 1000, 4),
                    "cost_usd": round(float(total_kw[t] * dt_h * fac.electricity_rate), 2),
                    **{f"power_mw_{po['workload']}": po["schedule"][t]["power_mw"] for po in pool_out},
                    **{f"cost_usd_{po['workload']}": po["schedule"][t]["cost_usd"] for po in pool_out},
                }
                for t in idx
            ],
            "summary": {
                "total_energy_mwh": round(float(total_kw.sum() * dt_h) / 1000, 3),
                "total_cost_usd": round(total_cost, 2),
                "baseline_always_on_cost_usd": round(baseline_total, 2),
                "savings_vs_always_on_usd": round(baseline_total - total_cost, 2),
                "savings_vs_always_on_pct": round((1 - total_cost / baseline_total) * 100, 2) if baseline_total > 0 else 0.0,
                "baseline_energy_mwh": round(baseline_mwh_total, 3),
                "energy_avoided_mwh": round(baseline_mwh_total - float(total_kw.sum() * dt_h) / 1000, 3),
                "peak_power_mw": round(float(total_kw.max()) / 1000, 3) if T else 0.0,
                "max_mw": fac.max_mw,
                "hours_at_cap": at_cap,
                "cap_exceeded_hours": int((cap_excess_kw > 1e-3).sum()),
                "horizon_hours": round(T * dt_h, 2),
                "interval_hours": dt_h,
                "solver_status": status,
                "solve_time_ms": round(solve_ms, 1),
            },
        },
    }
