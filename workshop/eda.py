"""Exploratory data analysis and feature engineering for the scheduling problem."""
from __future__ import annotations

import pandas as pd

from .core import CLOSE, PRIORITY_NAME, SLOT_MIN, Problem, _busy, _free, affected_ids, end_of, u2t, vehicle_busy


def free_slot_count(prob: Problem, sched: dict, bid: str) -> int:
    """Number of start times at which this booking could run without moving anyone else (scheduling flexibility)."""
    dur = prob.bookings[bid]["duration"]
    bay_busy, tech_busy = _busy(prob, sched, {bid})
    veh_busy = vehicle_busy(prob, sched, bid)
    bays, techs = prob.compat_bays(bid), prob.qualified_techs(bid)
    n = 0
    for s in range(max(prob.now, 0), CLOSE - dur + 1):
        e = s + dur
        if _free(veh_busy, s, e) and any(e <= prob.bay_end(b) and _free(bay_busy[b], s, e) for b in bays) and \
           any(prob.tech_window(t)[0] <= s and e <= prob.tech_window(t)[1] and _free(tech_busy[t], s, e) for t in techs):
            n += 1
    return n


def feature_table(prob: Problem, sched: dict) -> pd.DataFrame:
    """Per-booking scheduling inputs: expected wait, compatible bays, qualified technicians, free slots, value."""
    aff = set(affected_ids(prob, sched))
    rows = []
    for bid, bk in prob.bookings.items():
        a = sched.get(bid)
        rows.append({
            "booking": bid, "customer": bk["customer"], "job": bk["job"],
            "priority": PRIORITY_NAME[bk["priority"]], "fleet": bk["fleet"],
            "duration_min": bk["duration"] * SLOT_MIN,
            "compatible_bays": ", ".join(prob.compat_bays(bid)),
            "qualified_techs": ", ".join(prob.qualified_techs(bid)),
            "free_start_slots": free_slot_count(prob, sched, bid) if a else 0,
            "requested": u2t(bk["requested"]),
            "scheduled": u2t(a["start"]) if a else "UNPLACED",
            "expected_wait_min": (a["start"] - bk["requested"]) * SLOT_MIN if a else None,
            "revenue_aed": bk["revenue"], "sla_aed_per_hour": bk["sla_per_hour"],
            "affected": bid in aff,
        })
    return pd.DataFrame(rows)


def utilisation(prob: Problem, sched: dict) -> pd.DataFrame:
    """Share of each hour that every bay / technician is busy (technicians: of their shift time only)."""
    rows = []
    for kind, ids in (("Bay", sorted(prob.bays)), ("Technician", sorted(prob.techs))):
        for rid in ids:
            iv = [(a["start"], end_of(prob, b, a)) for b, a in sched.items()
                  if a and a["bay" if kind == "Bay" else "tech"] == rid]
            for h in range(10):                       # hours 08..17
                lo, hi = h * 4, h * 4 + 4
                avail = 4 if kind == "Bay" else max(0, min(hi, prob.techs[rid]["end"]) - max(lo, prob.techs[rid]["start"]))
                busy = sum(max(0, min(hi, e) - max(lo, s)) for s, e in iv)
                rows.append({"kind": kind, "resource": rid, "hour": f"{8 + h:02d}:00",
                             "utilisation": round(busy / avail, 2) if avail else None})
    return pd.DataFrame(rows)


def bottlenecks(prob: Problem, sched: dict) -> pd.DataFrame:
    """Demand vs capacity per equipment type: where is the day tight, and where is there a single point of failure?"""
    rows = []
    for eq in ("general", "ev", "heavy"):
        demand = sum(b["duration"] for b in prob.bookings.values() if b["equipment"] == eq) * SLOT_MIN / 60
        bays = [b for b, v in prob.bays.items() if eq in v["equipment"] and eq != "general"] if eq != "general" \
            else list(prob.bays)
        techs = [t for t, v in prob.techs.items() if eq in v["skills"]]
        tech_cap = sum(prob.techs[t]["end"] - prob.techs[t]["start"] for t in techs) * SLOT_MIN / 60
        rows.append({"equipment": eq, "jobs": sum(b["equipment"] == eq for b in prob.bookings.values()),
                     "demand_hours": round(demand, 1), "compatible_bays": len(bays),
                     "qualified_techs": len(techs), "technician_hours": round(tech_cap, 1),
                     "demand_vs_tech_capacity": round(demand / tech_cap, 2) if tech_cap else None,
                     "single_point_of_failure": len(bays) == 1 or len(techs) <= 1})
    return pd.DataFrame(rows)


def delay_by_hour(prob: Problem, orig: dict, new: dict) -> pd.DataFrame:
    """How delay builds up across the shift: delay minutes by original start hour."""
    rows = []
    for bid, a in orig.items():
        n = new.get(bid)
        if a is None:
            continue
        rows.append({"hour": f"{8 + a['start'] // 4:02d}:00", "booking": bid,
                     "delay_min": max(0, n["start"] - a["start"]) * SLOT_MIN if n else None,
                     "unplaced": n is None})
    df = pd.DataFrame(rows)
    return df.groupby("hour").agg(avg_delay_min=("delay_min", "mean"), max_delay_min=("delay_min", "max"),
                                  unplaced=("unplaced", "sum"), bookings=("booking", "count")).round(1).reset_index()
