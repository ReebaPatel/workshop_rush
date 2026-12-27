"""Automated safety tests.   Run:  python -m tests.test_regression

1. Every plan the agent proposes passes the independent validator, across random single and double breakdowns.
2. A second breakdown replanned from an approved first plan is still valid and never touches started work.
3. If the optimiser fails, safe_replan falls back to a plan that passes validation.
4. A booking with no usable bay or technician is reported unplaced, never forced into a plan.
5. The same vehicle is never in two bays at once, and the validator catches it if it were.
6. Replanning is reproducible: the same disruption always gives the same plan.
"""
import random

from workshop import core
from workshop.benchmark import make_scenarios
from workshop.core import affected_ids, baseline, safe_replan, validate
from workshop.datagen import DATA_DIR, load


def test_random_scenarios_valid(n=40):
    prob0, s0 = load(DATA_DIR)
    for sc in make_scenarios(prob0, n, seed=5):
        p = prob0.with_disruptions(sc["now"], sc["bay_down"], sc["tech_out"])
        for mode in ("protect_revenue", "balanced"):
            new, info = safe_replan(p, s0, mode, time_limit=3)
            assert not info["unsafe"], (sc, mode)
            assert validate(p, new, s0) == [], (sc, mode, validate(p, new, s0))
        nb, _ = baseline(p, s0)
        assert validate(p, nb, s0) == [], ("baseline invalid", sc)
    print(f"ok: {n} random scenarios, agent and baseline plans all valid")


def test_sequential_failures():
    prob0, s0 = load(DATA_DIR)
    rnd = random.Random(1)
    bays = sorted(prob0.bays)
    for _ in range(15):
        b1, b2 = rnd.sample(bays, 2)
        t1 = rnd.randint(4, 14); t2 = rnd.randint(t1, 24)
        p1 = prob0.with_disruptions(t1, {b1: t1})
        s1, i1 = safe_replan(p1, s0, time_limit=3)
        assert validate(p1, s1, s0) == []
        p2 = prob0.with_disruptions(t2, {b1: t1, b2: t2})
        s2, i2 = safe_replan(p2, s1, time_limit=3)
        assert validate(p2, s2, s1) == [], (b1, t1, b2, t2)
        assert not i2["unsafe"]
    print("ok: 15 sequential double failures, approved plan -> second failure all valid")


def test_fallback_when_solver_fails():
    prob0, s0 = load(DATA_DIR)
    p = prob0.with_disruptions(8, {"B2": 8})
    real = core.replan
    core.replan = lambda prob, sched, mode="x", time_limit=1: (dict(sched), {"status": "UNKNOWN", "seconds": 0.0})
    try:
        new, info = safe_replan(p, s0)
    finally:
        core.replan = real
    assert info["fallback"] and not info["unsafe"] and validate(p, new, s0) == []
    assert not affected_ids(p, new), "fallback left bookings on the broken bay"
    print("ok: solver failure falls back to a verified baseline plan")


def test_no_valid_slot_reported():
    prob0, s0 = load(DATA_DIR)
    p = prob0.with_disruptions(4, {"B3": 4})     # the only EV bay
    new, info = safe_replan(p, s0, time_limit=3)
    ev = [b for b, bk in p.bookings.items() if bk["equipment"] == "ev" and s0[b]["start"] + bk["duration"] > 4]
    assert ev and all(new[b] is None for b in ev), "EV jobs must be unplaced when the only EV bay is down"
    assert validate(p, new, s0) == []
    print(f"ok: {len(ev)} EV bookings correctly left unplaced when the only EV bay fails")


def test_same_vehicle_never_overlaps():
    prob0, s0 = load(DATA_DIR)
    by_vehicle = {}
    for b, bk in prob0.bookings.items():
        by_vehicle.setdefault(bk["vehicle"], []).append(b)
    shared = [v for v, bs in by_vehicle.items() if len(bs) > 1]
    assert shared, "test data should contain a double-booked vehicle"
    b1, b2 = by_vehicle[shared[0]][:2]
    # validator must catch a hand-made clash: put b2 at b1's start time in another free bay
    clash = dict(s0)
    other_bay = next(b for b in prob0.compat_bays(b2) if b != s0[b1]["bay"])
    clash[b2] = {"bay": other_bay, "tech": s0[b2]["tech"], "start": s0[b1]["start"]}
    assert any(v["type"] == "vehicle_overlap" for v in validate(prob0, clash)), "validator missed a vehicle clash"
    # and no agent or baseline plan may ever produce one
    for sc in make_scenarios(prob0, 60):
        p = prob0.with_disruptions(sc["now"], sc["bay_down"], sc["tech_out"])
        for plan in (safe_replan(p, s0, time_limit=3)[0], baseline(p, s0)[0]):
            assert not any(v["type"] == "vehicle_overlap" for v in validate(p, plan, s0)), sc
    print(f"ok: vehicle {shared[0]} ({b1}, {b2}) never in two bays at once across 60 scenarios")


def test_deterministic():
    prob0, s0 = load(DATA_DIR)
    p = prob0.with_disruptions(8, {"B2": 8})
    plans = [safe_replan(p, s0)[0] for _ in range(3)]
    assert plans[0] == plans[1] == plans[2], "same disruption gave different plans"
    print("ok: the same disruption gives the same plan on every run")


if __name__ == "__main__":
    test_random_scenarios_valid()
    test_sequential_failures()
    test_fallback_when_solver_fails()
    test_no_valid_slot_reported()
    test_same_vehicle_never_overlaps()
    test_deterministic()
    print("ALL TESTS PASSED")
