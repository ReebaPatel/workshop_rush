"""Benchmark: agent vs the simple baseline across many random breakdown scenarios.

Run:  python -m workshop.benchmark [N_SCENARIOS]
Writes results/benchmark.csv and results/benchmark_summary.md
"""
from __future__ import annotations

import os
import random
import sys

import pandas as pd

from .core import baseline, metrics, replan, u2t, validate
from .datagen import DATA_DIR, load


def make_scenarios(prob, n: int, seed: int = 11):
    rnd = random.Random(seed)
    bays, techs = sorted(prob.bays), sorted(prob.techs)
    out = []
    for i in range(n):
        now = rnd.randint(4, 24)                      # 09:00 - 14:00
        r = rnd.random()
        bay_down, tech_out = {}, {}
        if r < 0.55:
            bay_down = {rnd.choice(bays): now}
        elif r < 0.85:
            for b in rnd.sample(bays, 2):
                bay_down[b] = now
        else:
            bay_down = {rnd.choice(bays): now}
            tech_out = {rnd.choice(techs): now}
        out.append({"id": i + 1, "now": now, "bay_down": bay_down, "tech_out": tech_out})
    return out


def run(n: int = 60, time_limit: float = 4.0, out_dir: str = "results"):
    prob0, sched0 = load(DATA_DIR)
    rows = []
    for sc in make_scenarios(prob0, n):
        prob = prob0.with_disruptions(sc["now"], sc["bay_down"], sc["tech_out"])
        if not any(prob.bay_down.get(a["bay"], 99) < a["start"] + prob.bookings[b]["duration"] or
                   prob.tech_out.get(a["tech"], 99) < a["start"] + prob.bookings[b]["duration"]
                   for b, a in sched0.items()):
            continue  # nothing affected
        nb, tb = baseline(prob, sched0)
        na, info = replan(prob, sched0, "protect_revenue", time_limit)
        extra = {}
        for mode in ("min_moves", "balanced", "protect_priority"):   # for the trade-off (Pareto) view
            ns, inf2 = replan(prob, sched0, mode, time_limit)
            extra[f"agent_{mode}"] = (ns, metrics(prob, sched0, ns, inf2["seconds"]))
        desc = ", ".join([f"{b} down {u2t(t)}" for b, t in sc["bay_down"].items()] +
                         [f"{t} out {u2t(x)}" for t, x in sc["tech_out"].items()])
        for who, sched, m in (("baseline", nb, metrics(prob, sched0, nb, tb)),
                              ("agent", na, metrics(prob, sched0, na, info["seconds"]))):
            rows.append({"scenario": sc["id"], "hour": u2t(sc["now"])[:2] + ":00", "disruption": desc,
                         "method": who, **m})
        for who, (ns, m) in extra.items():
            rows.append({"scenario": sc["id"], "hour": u2t(sc["now"])[:2] + ":00", "disruption": desc,
                         "method": who, **m})
    df = pd.DataFrame(rows)
    os.makedirs(out_dir, exist_ok=True)
    df.to_csv(f"{out_dir}/benchmark.csv", index=False)

    cols = ["cost_total_aed", "cost_unplaced_aed", "cost_delay_aed", "moved", "unscheduled", "avg_wait_min", "max_wait_min",
            "high_priority_avg_wait_min", "other_avg_wait_min", "avg_delay_min", "max_delay_min", "high_priority_avg_delay_min", "violations", "replan_seconds"]
    main = df[df.method.isin(["baseline", "agent"])]
    summary = main.groupby("method")[cols].mean().round(2).loc[["baseline", "agent"]]
    wins = main.pivot(index="scenario", columns="method", values="unscheduled")
    both = main.pivot(index="scenario", columns="method", values="high_priority_avg_delay_min")
    pareto = df.groupby("method")[["cost_total_aed", "moved", "unscheduled", "high_priority_avg_delay_min"]].mean().round(1)
    pareto.to_csv(f"{out_dir}/pareto.csv")
    cost = main.pivot(index="scenario", columns="method", values="cost_total_aed")
    saved = cost.baseline - cost.agent
    md = [f"# Benchmark: {df.scenario.nunique()} random breakdown scenarios\n",
          f"{df.scenario.nunique()} random draws covering {df.disruption.nunique()} distinct disruptions "
          "(some draws repeat). The solver is single-threaded, so every rerun gives the same plans.\n",
          "Mean per scenario (lower is better for every column; AED figures use the cost model in the README). "
          "wait = start minus the customer's requested time; delay = start minus the start in the plan before the breakdown:\n",
          summary.to_markdown(), "",
          f"- Agent left fewer bookings unscheduled in {(wins.agent < wins.baseline).sum()} scenarios, "
          f"the same in {(wins.agent == wins.baseline).sum()}, more in {(wins.agent > wins.baseline).sum()}.",
          f"- High-priority delay: agent better in {(both.agent < both.baseline).sum()}, "
          f"equal in {(both.agent == both.baseline).sum()}, worse in {(both.agent > both.baseline).sum()}.",
          f"- **Average AED saved per breakdown: {saved.mean():,.0f}** "
          f"(median {saved.median():,.0f}; agent cheaper in {(saved > 0).sum()}, equal in {(saved == 0).sum()}, "
          f"costlier in {(saved < 0).sum()}; total {saved.sum():,.0f} AED over {len(saved)} scenarios).",
          f"- Constraint violations: agent {int(df[df.method == 'agent'].violations.sum())}, "
          f"baseline {int(df[df.method == 'baseline'].violations.sum())}.",
          f"- Slowest agent replan: {df[df.method == 'agent'].replan_seconds.max():.1f} s."]
    open(f"{out_dir}/benchmark_summary.md", "w").write("\n".join(md))
    print("\n".join(md))
    return df


if __name__ == "__main__" and not (len(sys.argv) > 1 and sys.argv[1] == "multiday"):
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 60)


def multi_day(days: int = 5, per_day: int = 12, time_limit: float = 4.0, out_dir: str = "results"):
    """Generalisation check: repeat the benchmark on several different synthetic workshop days.

    Run:  python -m workshop.benchmark multiday
    """
    import tempfile
    from .datagen import generate
    rows = []
    for d in range(days):
        with tempfile.TemporaryDirectory() as tmp:
            generate(seed=100 + 7 * d, out=tmp)
            prob0, sched0 = load(tmp)
        for sc in make_scenarios(prob0, per_day, seed=200 + d):
            prob = prob0.with_disruptions(sc["now"], sc["bay_down"], sc["tech_out"])
            nb, tb = baseline(prob, sched0)
            na, info = replan(prob, sched0, "protect_revenue", time_limit)
            for who, m in (("baseline", metrics(prob, sched0, nb, tb)),
                           ("agent", metrics(prob, sched0, na, info["seconds"]))):
                rows.append({"day": d + 1, "scenario": sc["id"], "method": who, **m})
    df = pd.DataFrame(rows)
    df.to_csv(f"{out_dir}/multiday.csv", index=False)
    cols = ["cost_total_aed", "high_priority_avg_delay_min", "avg_wait_min", "max_wait_min", "high_priority_avg_wait_min",
            "other_avg_wait_min", "avg_delay_min", "max_delay_min", "unscheduled", "moved", "violations"]
    per = df.groupby(["day", "method"])[cols].mean().round(1).unstack("method")
    overall = df.groupby("method")[cols].mean().round(2).loc[["baseline", "agent"]]
    cost = df.pivot_table(index=["day", "scenario"], columns="method", values="cost_total_aed")
    md = [f"# Generalisation: {days} different synthetic workshop days x {per_day} breakdowns each\n",
          "Overall means (lower is better):\n", overall.to_markdown(), "",
          f"- Agent cost <= baseline cost in {(cost.agent <= cost.baseline).sum()} of {len(cost)} scenarios; "
          f"costlier in {(cost.agent > cost.baseline).sum()}.",
          f"- Constraint violations: agent {int(df[df.method == 'agent'].violations.sum())}, "
          f"baseline {int(df[df.method == 'baseline'].violations.sum())}.",
          "", "Per-day mean cost (AED) and High-priority delay (min):\n",
          per[["cost_total_aed", "high_priority_avg_delay_min"]].to_markdown()]
    open(f"{out_dir}/multiday_summary.md", "w").write("\n".join(md))
    print("\n".join(md))


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "multiday":
    multi_day()
