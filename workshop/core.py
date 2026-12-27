"""Core scheduling logic for Workshop Rush.

Time model
----------
The working day is divided into 15-minute slots ("units"). Unit 0 = 08:00 and
CLOSE (= 40) = 18:00. All scheduling maths is done in integer units.

Data model
----------
Problem   : bays, technicians, bookings and the current disruptions.
Schedule  : dict  booking_id -> {"bay": str, "tech": str, "start": int}  or None (unplaced).
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

SLOT_MIN = 15
DAY_START_MIN = 8 * 60
CLOSE = 40  # 18:00
PRIORITY_NAME = {1: "High", 2: "Medium", 3: "Low"}

# ---- Commercial assumptions (all in AED; clearly assumptions, not real data) ----
MARGIN = 0.40            # gross margin on job revenue
GOODWILL_AED = 100       # refund / goodwill / churn-risk cost if a customer is not served today
MOVE_COST_AED = 40       # admin cost of re-contacting and re-slotting one customer
OT_MULTIPLIER = 1.5      # overtime pay multiplier
GRACE_UNITS = {True: 2, False: 3}   # free delay before penalties: fleet 30 min, retail 45 min


REBOOK_ACCEPT = 0.8      # share of customers who accept a next-day rebooking instead of leaving


def unplaced_cost(bk: dict) -> int:
    """AED lost if the booking cannot be served today: gross margin + goodwill (+ a day of fleet SLA exposure)."""
    return round(bk["revenue"] * MARGIN) + GOODWILL_AED + (bk["sla_per_hour"] * 8 if bk["fleet"] else 0)


def delay_cost(bk: dict, delay_units: int) -> int:
    """AED SLA / goodwill penalty for being served `delay_units` slots late (after the grace period)."""
    late = max(0, delay_units - GRACE_UNITS[bk["fleet"]])
    return round(late * bk["sla_per_hour"] / 4)


def u2t(u: int) -> str:
    m = DAY_START_MIN + int(u) * SLOT_MIN
    return f"{m // 60:02d}:{m % 60:02d}"


def t2u(s: str) -> int:
    h, m = (int(x) for x in s.split(":"))
    return round((h * 60 + m - DAY_START_MIN) / SLOT_MIN)


# --------------------------------------------------------------------------- #
# Problem definition
# --------------------------------------------------------------------------- #
@dataclass
class Problem:
    bays: dict       # id -> {"equipment": set[str]}
    techs: dict      # id -> {"skills": set[str], "start": int, "end": int}
    bookings: dict   # id -> {customer, vehicle, job, equipment, duration, priority, requested}
    now: int = 0
    bay_down: dict = field(default_factory=dict)   # bay_id  -> unit from which it is unusable
    tech_out: dict = field(default_factory=dict)   # tech_id -> unit from which unavailable
    parts_ready: dict = field(default_factory=dict)  # booking_id -> unit before which it cannot start (parts delayed)

    def bay_end(self, b: str, horizon: int = CLOSE) -> int:
        return min(horizon, self.bay_down.get(b, horizon))

    def tech_window(self, t: str, overtime: int = 0) -> tuple[int, int]:
        s = self.techs[t]
        return s["start"], min(s["end"] + overtime, self.tech_out.get(t, CLOSE + overtime))

    def compat_bays(self, bid: str) -> list[str]:
        eq = self.bookings[bid]["equipment"]
        return sorted(b for b, v in self.bays.items() if eq in v["equipment"])

    def qualified_techs(self, bid: str) -> list[str]:
        eq = self.bookings[bid]["equipment"]
        return sorted(t for t, v in self.techs.items() if eq in v["skills"])

    def with_disruptions(self, now: int, bay_down: dict | None = None, tech_out: dict | None = None,
                         parts_ready: dict | None = None) -> "Problem":
        p = copy.copy(self)
        p.now = now
        p.bay_down = dict(bay_down or {})
        p.tech_out = dict(tech_out or {})
        p.parts_ready = dict(parts_ready or {})
        return p


def end_of(prob: Problem, bid: str, a: dict) -> int:
    return a["start"] + prob.bookings[bid]["duration"]


def is_affected(prob: Problem, bid: str, a: dict | None) -> bool:
    """A booking is affected if its bay or technician is unavailable before it finishes, or its parts are late."""
    if a is None:
        return False
    if a["start"] >= prob.now and a["start"] < prob.parts_ready.get(bid, 0):
        return True
    e = end_of(prob, bid, a)
    if a["bay"] in prob.bay_down and e > prob.bay_down[a["bay"]]:
        return True
    if a["tech"] in prob.tech_out and e > prob.tech_out[a["tech"]]:
        return True
    return False


def affected_ids(prob: Problem, sched: dict) -> list[str]:
    return [b for b, a in sched.items() if is_affected(prob, b, a)]


def is_frozen(prob: Problem, bid: str, a: dict | None) -> bool:
    """Work that has already started (and is not hit by the disruption) cannot be touched."""
    return a is not None and a["start"] < prob.now and not is_affected(prob, bid, a)


# --------------------------------------------------------------------------- #
# Free-slot search (used by the baseline and by escalation suggestions)
# --------------------------------------------------------------------------- #
def _busy(prob: Problem, sched: dict, ignore) -> tuple[dict, dict]:
    bay_busy = {b: [] for b in prob.bays}
    tech_busy = {t: [] for t in prob.techs}
    for bid, a in sched.items():
        if a is None or bid in ignore:
            continue
        s, e = a["start"], end_of(prob, bid, a)
        bay_busy[a["bay"]].append((s, e))
        tech_busy[a["tech"]].append((s, e))
    return bay_busy, tech_busy


def _free(intervals, s, e) -> bool:
    return all(e <= x or s >= y for x, y in intervals)


def vehicle_busy(prob: Problem, sched: dict, bid: str, ignore=()) -> list[tuple[int, int]]:
    """Times when the same vehicle is already booked in for another job (a car can only be in one bay)."""
    veh = prob.bookings[bid]["vehicle"]
    return [(a["start"], end_of(prob, o, a)) for o, a in sched.items()
            if a is not None and o != bid and o not in ignore and prob.bookings[o]["vehicle"] == veh]


def find_slot(prob: Problem, sched: dict, bid: str, earliest: int, ignore=(), overtime: int = 0):
    """Earliest (start, bay, tech) where booking `bid` fits without moving anyone else."""
    bk = prob.bookings[bid]
    dur = bk["duration"]
    horizon = CLOSE + overtime
    bay_busy, tech_busy = _busy(prob, sched, set(ignore) | {bid})
    veh_busy = vehicle_busy(prob, sched, bid, ignore)
    bays, techs = prob.compat_bays(bid), prob.qualified_techs(bid)
    for s in range(max(0, earliest), horizon - dur + 1):
        e = s + dur
        if not _free(veh_busy, s, e):
            continue
        for b in bays:
            if e > prob.bay_end(b, horizon) or not _free(bay_busy[b], s, e):
                continue
            for t in techs:
                ws, we = prob.tech_window(t, overtime)
                if s >= ws and e <= we and _free(tech_busy[t], s, e):
                    return {"bay": b, "tech": t, "start": s}
    return None


# --------------------------------------------------------------------------- #
# Baseline: "move each affected booking to the next compatible free slot"
# --------------------------------------------------------------------------- #
def baseline(prob: Problem, sched: dict) -> tuple[dict, float]:
    t0 = time.perf_counter()
    new = dict(sched)
    todo = sorted(affected_ids(prob, sched), key=lambda b: (sched[b]["start"], b))
    for bid in todo:
        new[bid] = None
    for bid in todo:
        earliest = max(prob.now, sched[bid]["start"], prob.parts_ready.get(bid, 0))
        new[bid] = find_slot(prob, new, bid, earliest)
    return new, time.perf_counter() - t0


# --------------------------------------------------------------------------- #
# The agent: constraint-programming replan (OR-Tools CP-SAT)
# --------------------------------------------------------------------------- #
PLAN_MODES = {
    "protect_revenue":  dict(money=True,
                             label="Protect revenue: minimise total AED lost (lost jobs + SLA penalties + re-contact cost)"),
    "balanced":         dict(pw={1: 5, 2: 3, 3: 1},   delay=2, move=20,  unplaced=3000,
                             label="Balanced: weigh moves, delays and priority together"),
    "min_moves":        dict(pw={1: 5, 2: 3, 3: 1},   delay=1, move=150, unplaced=3000,
                             label="Fewest moves: disturb as few customers as possible"),
    "protect_priority": dict(pw={1: 30, 2: 6, 3: 1},  delay=3, move=8,   unplaced=3000,
                             label="Protect priority: keep High-priority customers on time"),
}


def replan(prob: Problem, sched: dict, mode: str = "balanced", time_limit: float = 6.0):
    """Return (new_schedule, info). Frozen work is untouched; everything else may be re-optimised."""
    t0 = time.perf_counter()
    W = PLAN_MODES[mode]
    m = cp_model.CpModel()
    bay_iv = {b: [] for b in prob.bays}
    tech_iv = {t: [] for t in prob.techs}
    veh_iv = {}          # vehicle -> intervals: the same car cannot be in two bays at once
    obj, handles = [], {}

    for bid, bk in prob.bookings.items():
        a = sched.get(bid)
        dur = bk["duration"]
        if is_frozen(prob, bid, a):
            bay_iv[a["bay"]].append(m.NewFixedSizeIntervalVar(a["start"], dur, f"fb_{bid}"))
            tech_iv[a["tech"]].append(m.NewFixedSizeIntervalVar(a["start"], dur, f"ft_{bid}"))
            veh_iv.setdefault(bk["vehicle"], []).append(m.NewFixedSizeIntervalVar(a["start"], dur, f"fv_{bid}"))
            continue

        aff = is_affected(prob, bid, a)
        ref = a["start"] if a else bk["requested"]
        pull = bool(W.get("money")) and bk.get("flexible", False)   # flexible customers may be called in early
        lb = max(prob.now if pull else max(prob.now, ref), prob.parts_ready.get(bid, 0))
        ub = CLOSE - dur
        pw = W["pw"][bk["priority"]] if not W.get("money") else 1
        bays, techs = prob.compat_bays(bid), prob.qualified_techs(bid)
        placed = m.NewBoolVar(f"placed_{bid}")

        if lb > ub or not bays or not techs:
            m.Add(placed == 0)
            handles[bid] = None  # impossible regardless of the plan: constant cost, left out of the objective
            continue

        start = m.NewIntVar(lb, ub, f"start_{bid}")
        bv, tv = {}, {}
        for b in bays:
            v = m.NewBoolVar(f"bay_{bid}_{b}")
            bv[b] = v
            m.Add(start + dur <= prob.bay_end(b)).OnlyEnforceIf(v)
            bay_iv[b].append(m.NewOptionalFixedSizeIntervalVar(start, dur, v, f"ib_{bid}_{b}"))
        for t in techs:
            v = m.NewBoolVar(f"tech_{bid}_{t}")
            tv[t] = v
            ws, we = prob.tech_window(t)
            m.Add(start >= ws).OnlyEnforceIf(v)
            m.Add(start + dur <= we).OnlyEnforceIf(v)
            tech_iv[t].append(m.NewOptionalFixedSizeIntervalVar(start, dur, v, f"it_{bid}_{t}"))
        m.Add(sum(bv.values()) == placed)
        m.Add(sum(tv.values()) == placed)
        m.Add(start == lb).OnlyEnforceIf(placed.Not())
        veh_iv.setdefault(bk["vehicle"], []).append(m.NewOptionalFixedSizeIntervalVar(start, dur, placed, f"iv_{bid}"))

        keep = None
        if a and not aff and a["bay"] in bv and a["tech"] in tv and lb <= a["start"] <= ub:
            keep = m.NewBoolVar(f"keep_{bid}")
            m.Add(start == a["start"]).OnlyEnforceIf(keep)
            m.Add(bv[a["bay"]] == 1).OnlyEnforceIf(keep)
            m.Add(tv[a["tech"]] == 1).OnlyEnforceIf(keep)
            m.AddImplication(keep, placed)

        moved_term = placed - keep if keep is not None else placed
        if W.get("money"):
            late = m.NewIntVar(0, CLOSE, f"late_{bid}")
            m.Add(late >= start - ref - GRACE_UNITS[bk["fleet"]]).OnlyEnforceIf(placed)
            obj.append(unplaced_cost(bk) * (1 - placed))
            obj.append(round(bk["sla_per_hour"] / 4) * late)
            obj.append(MOVE_COST_AED * moved_term)
        else:
            obj.append(W["unplaced"] * pw * (1 - placed))
            obj.append(W["delay"] * pw * (start - ref))
            obj.append(W["move"] * moved_term)
        if a and a["bay"] in bv:
            obj.append(3 * (placed - bv[a["bay"]]))  # tie-break: stay in the same bay
        handles[bid] = (placed, start, bv, tv)

    for ivs in list(bay_iv.values()) + list(tech_iv.values()) + list(veh_iv.values()):
        if len(ivs) > 1:
            m.AddNoOverlap(ivs)

    m.Minimize(sum(obj))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    # One worker keeps plans reproducible: the same disruption gives the same plan on every machine and every run.
    # (With several parallel workers, CP-SAT returns a different, equally cheap plan each time.)
    solver.parameters.num_workers = 1
    solver.parameters.absolute_gap_limit = 5
    solver.parameters.random_seed = 7
    status = solver.Solve(m)

    new = dict(sched)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return new, {"status": solver.StatusName(status), "seconds": time.perf_counter() - t0}
    for bid, h in handles.items():
        if h is None or not solver.Value(h[0]):
            new[bid] = None
            continue
        placed, start, bv, tv = h
        new[bid] = {
            "bay": next(b for b, v in bv.items() if solver.Value(v)),
            "tech": next(t for t, v in tv.items() if solver.Value(v)),
            "start": solver.Value(start),
        }
    return new, {"status": solver.StatusName(status), "objective": solver.ObjectiveValue(),
                 "seconds": time.perf_counter() - t0}


def safe_replan(prob: Problem, sched: dict, mode: str = "protect_revenue", time_limit: float = 6.0):
    """Replan, but never hand back an unverified plan.

    If the solver fails or its plan breaks any rule (checked by the independent validator), fall back to the
    simple baseline plan. `info["fallback"]` tells the UI; `info["unsafe"]` is True only if even the fallback
    fails validation, in which case the plan must not be approved.
    """
    new, info = replan(prob, sched, mode, time_limit)
    info = dict(info, fallback=False)
    if info["status"] in ("OPTIMAL", "FEASIBLE") and not validate(prob, new, sched):
        info["unsafe"] = False
        return new, info
    base, _ = baseline(prob, sched)
    info.update(fallback=True, unsafe=bool(validate(prob, base, sched)))
    return base, info


# --------------------------------------------------------------------------- #
# Independent validator (does NOT trust the solver)
# --------------------------------------------------------------------------- #
def validate(prob: Problem, sched: dict, orig: dict | None = None) -> list[dict]:
    v = []

    def add(kind, bid, msg):
        v.append({"type": kind, "booking": bid, "detail": msg})

    bay_use = {b: [] for b in prob.bays}
    tech_use = {t: [] for t in prob.techs}
    veh_use = {}     # the same vehicle cannot be worked on in two bays at once
    for bid, a in sched.items():
        if a is None:
            continue
        bk = prob.bookings[bid]
        s, e = a["start"], end_of(prob, bid, a)
        if a["bay"] not in prob.bays or bk["equipment"] not in prob.bays[a["bay"]]["equipment"]:
            add("bay_compatibility", bid, f"{a['bay']} lacks {bk['equipment']} equipment")
        if a["tech"] not in prob.techs or bk["equipment"] not in prob.techs[a["tech"]]["skills"]:
            add("technician_skill", bid, f"{a['tech']} lacks {bk['equipment']} skill")
        if s < 0 or e > CLOSE:
            add("opening_hours", bid, f"{u2t(s)}-{u2t(e)} outside opening hours")
        if s < prob.parts_ready.get(bid, 0):
            add("parts_not_ready", bid, f"starts {u2t(s)} before parts arrive at {u2t(prob.parts_ready[bid])}")
        if a["bay"] in prob.bays and e > prob.bay_end(a["bay"]):
            add("bay_out_of_service", bid, f"{a['bay']} unavailable from {u2t(prob.bay_end(a['bay']))}")
        if a["tech"] in prob.techs:
            ws, we = prob.tech_window(a["tech"])
            if s < ws or e > we:
                add("technician_shift", bid, f"{a['tech']} not on shift {u2t(s)}-{u2t(e)}")
        bay_use.setdefault(a["bay"], []).append((s, e, bid))
        tech_use.setdefault(a["tech"], []).append((s, e, bid))
        veh_use.setdefault(bk["vehicle"], []).append((s, e, bid))
    for kind, use in (("bay_overlap", bay_use), ("technician_overlap", tech_use), ("vehicle_overlap", veh_use)):
        for res, ivs in use.items():
            for i in range(len(ivs)):
                for j in range(i + 1, len(ivs)):
                    (s1, e1, b1), (s2, e2, b2) = ivs[i], ivs[j]
                    if s1 < e2 and s2 < e1:
                        add(kind, b1, f"{b1} and {b2} overlap on {res}")
    if orig is not None:
        for bid, a in orig.items():
            if is_frozen(prob, bid, a) and sched.get(bid) != a:
                add("frozen_booking_changed", bid, "work already started was altered")
            n = sched.get(bid)
            if n is not None and n != a and n["start"] < prob.now:
                add("scheduled_in_past", bid, f"new start {u2t(n['start'])} is before now")
            if (n is not None and a is not None and n["start"] < a["start"]
                    and not prob.bookings[bid].get("flexible", False)):
                add("moved_earlier", bid, f"customer moved earlier ({u2t(a['start'])} -> {u2t(n['start'])}) "
                                          f"without agreeing to it")
    return v


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def financial(prob: Problem, orig: dict, new: dict) -> dict:
    """AED cost of a plan relative to the original plan (same model for every method)."""
    lost = delay = moves = 0
    for bid, a in orig.items():
        if a is None:
            continue
        n, bk = new.get(bid), prob.bookings[bid]
        if n is None:
            lost += unplaced_cost(bk)
            continue
        delay += delay_cost(bk, n["start"] - a["start"])
        if n != a:
            moves += MOVE_COST_AED
    return {"cost_unplaced_aed": lost, "cost_delay_aed": delay, "cost_moves_aed": moves,
            "cost_total_aed": lost + delay + moves}


def metrics(prob: Problem, orig: dict, new: dict, seconds: float) -> dict:
    """Two time measures, both over the bookings that are still placed:
    - delay = new start minus the start in the plan before this replan (extra waiting the replan causes)
    - wait  = new start minus the customer's requested time (total waiting, as the customer sees it)
    """
    delays, waits, prio1, wait_hp, wait_other = [], [], [], [], []
    moved = unplaced = 0
    for bid, a in orig.items():
        n = new.get(bid)
        if a is None:
            continue
        if n is None:
            unplaced += 1
            continue
        d = max(0, n["start"] - a["start"]) * SLOT_MIN
        delays.append(d)
        w = max(0, n["start"] - prob.bookings[bid]["requested"]) * SLOT_MIN
        waits.append(w)
        if prob.bookings[bid]["priority"] == 1:
            prio1.append(d)
            wait_hp.append(w)
        else:
            wait_other.append(w)
        if n != a:
            moved += 1
    return {
        "affected": len(affected_ids(prob, orig)),
        "moved": moved,
        "unscheduled": unplaced,
        "avg_wait_min": round(sum(waits) / len(waits), 1) if waits else 0.0,
        "max_wait_min": max(waits) if waits else 0,
        "high_priority_avg_wait_min": round(sum(wait_hp) / len(wait_hp), 1) if wait_hp else 0.0,
        "other_avg_wait_min": round(sum(wait_other) / len(wait_other), 1) if wait_other else 0.0,
        "avg_delay_min": round(sum(delays) / len(delays), 1) if delays else 0.0,
        "max_delay_min": max(delays) if delays else 0,
        "high_priority_avg_delay_min": round(sum(prio1) / len(prio1), 1) if prio1 else 0.0,
        "high_priority_max_delay_min": max(prio1) if prio1 else 0,
        "violations": len(validate(prob, new, orig)),
        "replan_seconds": round(seconds, 3),
        **financial(prob, orig, new),
    }
