"""Resilience report: which single failure would hurt the workshop most (in AED)?

Run:  python -m workshop.resilience      -> results/resilience.csv
Every bay and every technician is "failed" at several times of day; the agent and the baseline each
replan, and we compare the AED cost. This turns a reactive tool into planning advice for the owner.
"""
from __future__ import annotations

import os

import pandas as pd

from .core import affected_ids, baseline, financial, replan, u2t
from .datagen import DATA_DIR, load

TIMES = [4, 12, 20]   # 09:00, 11:00, 13:00


def run(time_limit: float = 3.0, out_dir: str = "results") -> pd.DataFrame:
    prob0, sched0 = load(DATA_DIR)
    rows = []
    for kind, ids in (("bay", sorted(prob0.bays)), ("technician", sorted(prob0.techs))):
        for rid in ids:
            for now in TIMES:
                prob = prob0.with_disruptions(now, {rid: now} if kind == "bay" else {}, {rid: now} if kind == "technician" else {})
                aff = affected_ids(prob, sched0)
                if not aff:
                    cost_b = cost_a = 0
                else:
                    nb, _ = baseline(prob, sched0)
                    na, _ = replan(prob, sched0, "protect_revenue", time_limit)
                    cost_b = financial(prob, sched0, nb)["cost_total_aed"]
                    cost_a = financial(prob, sched0, na)["cost_total_aed"]
                rows.append({"type": kind, "resource": rid, "fails_at": u2t(now), "bookings_affected": len(aff),
                             "cost_baseline_aed": cost_b, "cost_agent_aed": cost_a})
    df = pd.DataFrame(rows)
    os.makedirs(out_dir, exist_ok=True)
    df.to_csv(f"{out_dir}/resilience_detail.csv", index=False)
    return df


def summarise(df: pd.DataFrame) -> pd.DataFrame:
    g = df.groupby(["type", "resource"]).agg(
        avg_bookings_affected=("bookings_affected", "mean"),
        avg_cost_agent_aed=("cost_agent_aed", "mean"),
        avg_cost_baseline_aed=("cost_baseline_aed", "mean")).round(0).reset_index()
    return g.sort_values("avg_cost_agent_aed", ascending=False).reset_index(drop=True)


if __name__ == "__main__":
    d = run()
    s = summarise(d)
    s.to_csv("results/resilience.csv", index=False)
    print(s.to_string(index=False))
