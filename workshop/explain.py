"""Human-readable explanations, escalation options and the manager hand-off summary."""
from __future__ import annotations

from .core import (CLOSE, GOODWILL_AED, MARGIN, OT_MULTIPLIER, PRIORITY_NAME, REBOOK_ACCEPT, SLOT_MIN, Problem,
                   affected_ids, delay_cost, end_of, find_slot, is_affected, u2t, unplaced_cost)


def _label(prob: Problem, bid: str) -> str:
    b = prob.bookings[bid]
    return f"{bid} ({b['customer']}, {b['job']}, {PRIORITY_NAME[b['priority']]} priority)"


def explain_changes(prob: Problem, old: dict, new: dict) -> list[dict]:
    """One entry per booking whose plan changed, with a plain-English reason."""
    out = []
    changed = [b for b in prob.bookings if old.get(b) != new.get(b)]
    for bid in changed:
        a, n = old.get(bid), new.get(bid)
        bk = prob.bookings[bid]
        if n is None and a is None:
            continue
        if n is None:
            out.append({"booking": bid, "kind": "unplaced", "text":
                        f"{_label(prob, bid)} could NOT be placed. " + _why_unplaced(prob, old, new, bid)})
            continue
        # why did it change?
        if a is None:
            why = "It was unscheduled before and now has a valid slot."
        elif is_affected(prob, bid, a):
            bits = []
            if a["bay"] in prob.bay_down and end_of(prob, bid, a) > prob.bay_down[a["bay"]]:
                bits.append(f"its bay {a['bay']} is out of service from {u2t(prob.bay_down[a['bay']])}")
            if a["tech"] in prob.tech_out and end_of(prob, bid, a) > prob.tech_out[a["tech"]]:
                bits.append(f"technician {a['tech']} is unavailable from {u2t(prob.tech_out[a['tech']])}")
            if a["start"] < prob.parts_ready.get(bid, 0):
                bits.append(f"its parts are delayed until {u2t(prob.parts_ready[bid])}")
            ok = [b for b in prob.compat_bays(bid) if prob.bay_end(b) > prob.now]
            joined = " and ".join(bits)
            why = (f"{joined[:1].upper() + joined[1:]}. It needs {bk['equipment'].upper()} equipment, "
                   f"so the usable bays are {', '.join(ok) or 'none'}.")
        else:
            blockers = [x for x in affected_ids(prob, old)
                        if new.get(x) and new[x]["bay"] == a["bay"]
                        and new[x]["start"] < a["start"] + bk["duration"] and a["start"] < new[x]["start"] + prob.bookings[x]["duration"]]
            if blockers:
                why = (f"Not directly affected, but moved to free its old {a['bay']} slot for displaced booking "
                       f"{', '.join(blockers)}.")
            else:
                why = "Not directly affected, but re-timed so the overall plan has less total delay."
        parts = []
        if a is None or a["bay"] != n["bay"]:
            parts.append(f"bay {a['bay'] if a else '-'} → {n['bay']}")
        if a is None or a["start"] != n["start"]:
            d = (n["start"] - a["start"]) * SLOT_MIN if a else 0
            parts.append(f"{u2t(a['start']) if a else '-'} → {u2t(n['start'])}" + (f" ({d:+d} min)" if a else ""))
        if a is None or a["tech"] != n["tech"]:
            parts.append(f"technician {a['tech'] if a else '-'} → {n['tech']}")
        out.append({"booking": bid, "kind": "moved", "text":
                    f"{_label(prob, bid)}: {'; '.join(parts)}. {why}"})
    return out


def _why_unplaced(prob: Problem, old: dict, new: dict, bid: str) -> str:
    bk = prob.bookings[bid]
    usable = [b for b in prob.compat_bays(bid) if prob.bay_end(b) > prob.now]
    techs = [t for t in prob.qualified_techs(bid) if prob.tech_window(t)[1] > prob.now]
    if not usable:
        return (f"Every bay with {bk['equipment'].upper()} equipment ({', '.join(prob.compat_bays(bid))}) "
                f"is out of service.")
    if not techs:
        return f"No technician with the {bk['equipment'].upper()} skill is available."
    return ("Compatible bays and technicians exist, but none is free for "
            f"{bk['duration'] * SLOT_MIN} minutes before closing without displacing higher-priority work.")


def escalation_options(prob: Problem, old: dict, new: dict, bid: str) -> list[dict]:
    """Ranked options for a booking the agent could not place, each with its net AED value vs losing the job."""
    bk = prob.bookings[bid]
    loss = unplaced_cost(bk)
    ref = old[bid]["start"] if old.get(bid) else bk["requested"]
    opts = []

    # 1. Overtime / late finish today
    slot = find_slot(prob, new, bid, prob.now, overtime=8)  # up to 2 h overtime
    if slot:
        t, e = slot["tech"], slot["start"] + bk["duration"]
        ot_h = max(0, e - prob.techs[t]["end"]) * SLOT_MIN / 60
        ot_cost = round(ot_h * prob.techs[t]["hourly"] * OT_MULTIPLIER)
        net = loss - delay_cost(bk, slot["start"] - ref) - ot_cost
        what = (f"Approve {ot_h:g} h overtime for technician {t}" if ot_h else f"Use free slot with technician {t}")
        opts.append({"kind": "overtime", "net_aed": net, "text":
                     f"{what}: bay {slot['bay']} {u2t(slot['start'])}-{u2t(e)} today "
                     f"(job margin AED {round(bk['revenue'] * MARGIN)}, overtime cost AED {ot_cost})."})
    # 2. Bump the cheapest-to-lose lower-priority booking that has not started
    cands = sorted((o for o, a in new.items() if a and o != bid and a["start"] >= prob.now
                    and prob.bookings[o]["priority"] > bk["priority"]), key=lambda o: unplaced_cost(prob.bookings[o]))
    for other in cands:
        sl = find_slot(prob, new, bid, prob.now, ignore={other})
        if sl:
            worst = unplaced_cost(prob.bookings[other])
            opts.append({"kind": "bump", "net_aed": loss - delay_cost(bk, sl["start"] - ref) - worst, "text":
                         f"Bump lower-priority {_label(prob, other)} to free bay {sl['bay']} at {u2t(sl['start'])} "
                         f"(worst case that customer is lost: AED {worst})."})
            break
    # 3. Next working day
    if prob.compat_bays(bid) and prob.qualified_techs(bid):
        first = min(prob.techs[t]["start"] for t in prob.qualified_techs(bid))
        opts.append({"kind": "rebook", "net_aed": round(REBOOK_ACCEPT * bk["revenue"] * MARGIN), "text":
                     f"Re-book for the next working day at {u2t(max(0, first))} (assumes {REBOOK_ACCEPT:.0%} of customers "
                     f"accept; customer must be contacted)."})
    else:
        opts.append({"kind": "refer", "net_aed": 0, "text":
                     f"Refer to a partner workshop / mobile technician: no {bk['equipment'].upper()}-capable "
                     f"technician is available today."})
    opts.sort(key=lambda o: -o["net_aed"])
    for i, o in enumerate(opts):
        o["badge"] = ("Recommended" if i == 0 and o["net_aed"] > 0 else
                      "Worth considering" if o["net_aed"] > 0 else "Not worth it")
    return opts


def _customer_cause(prob: Problem, bid: str, a: dict | None) -> str:
    """Plain, customer-facing reason for the change (no internal detail)."""
    if a is not None and a["start"] >= prob.now and a["start"] < prob.parts_ready.get(bid, 0):
        return "a delay in the parts delivery for your job"
    if a is not None and a["bay"] in prob.bay_down and end_of(prob, bid, a) > prob.bay_down[a["bay"]]:
        return "an equipment issue in one of our service bays"
    if a is not None and a["tech"] in prob.tech_out and end_of(prob, bid, a) > prob.tech_out[a["tech"]]:
        return "an unexpected staff absence"
    return "a change to our workshop schedule today"


def customer_messages(prob: Problem, old: dict, new: dict, changes: list[dict]) -> list[dict]:
    """Ready-to-send WhatsApp/SMS text per affected customer, with a retention offer for loyal customers."""
    out = []
    for c in changes:
        bid = c["booking"]
        bk, a, n = prob.bookings[bid], old.get(bid), new.get(bid)
        if n is not None and a is not None and n["start"] == a["start"]:
            continue   # same time (only bay/technician changed): the customer notices nothing, no message needed
        first = bk["customer"].split()[0]
        veh = bk["vehicle"].split(" (")[0]
        cause = _customer_cause(prob, bid, a)
        voucher = 0
        if n is None:
            text = (f"Hi {first}, we're very sorry: {cause} means we cannot service your "
                    f"{veh} ({bk['job']}) today. We will call you to re-book at the earliest slot tomorrow.")
        else:
            delay = (n["start"] - a["start"]) * SLOT_MIN if a else 0
            text = (f"Hi {first}, due to {cause} your {veh} service ({bk['job']}) is now at "
                    f"{u2t(n['start'])} (was {u2t(a['start']) if a else 'unscheduled'}). It will be ready by "
                    f"{u2t(n['start'] + bk['duration'])}. Sorry for the change.")
            if delay >= 45 and bk["visits"] >= 4 and not bk["fleet"]:
                voucher = 80
                text += (f" As a valued customer ({bk['visits']} visits) here is an AED {voucher} loyalty voucher "
                         f"on your next visit.")
            if bk["fleet"]:
                text += " Your account manager will confirm the fleet schedule with you directly."
        out.append({"booking": bid, "customer": bk["customer"], "text": text, "voucher_aed": voucher})
    return out


def manager_summary(prob: Problem, old: dict, new: dict, changes: list[dict], m_agent: dict, m_base: dict,
                    disruption_text: str, vouchers_aed: int = 0) -> str:
    moved = [c for c in changes if c["kind"] == "moved"]
    unplaced = [c for c in changes if c["kind"] == "unplaced"]
    saved = m_base["cost_total_aed"] - m_agent["cost_total_aed"]
    lines = [f"**Situation:** {disruption_text}",
             f"**Affected bookings:** {m_agent['affected']}.  "
             f"**Proposed changes:** {len(moved)} rescheduled, {len(unplaced)} could not be placed.",
             f"**Estimated cost of disruption:** AED {m_agent['cost_total_aed']:,} with this plan "
             f"(lost jobs AED {m_agent['cost_unplaced_aed']:,}, SLA/delay AED {m_agent['cost_delay_aed']:,}, "
             f"re-contact AED {m_agent['cost_moves_aed']:,}) versus AED {m_base['cost_total_aed']:,} with the simple "
             f"next-free-slot baseline: **{'saves' if saved >= 0 else 'costs'} AED {abs(saved):,}**.",
             f"**Extra delay vs the current plan:** average {m_agent['avg_delay_min']} min, longest {m_agent['max_delay_min']} min; "
             f"fleet/High-priority average {m_agent['high_priority_avg_delay_min']} min "
             f"(baseline: {m_base['avg_delay_min']} / {m_base['max_delay_min']} / {m_base['high_priority_avg_delay_min']} min).",
             f"**Customer wait from requested time:** average {m_agent['avg_wait_min']} min, longest {m_agent['max_wait_min']} min "
             f"(baseline: {m_base['avg_wait_min']} / {m_base['max_wait_min']} min).",
             f"**Rule check:** {m_agent['violations']} constraint violations (independently verified).",
             "**Nothing is applied until you press Approve.**"]
    if vouchers_aed:
        lines.append(f"**Retention offers:** loyalty vouchers worth AED {vouchers_aed} included in the customer messages.")
    if unplaced:
        lines.append(f"**Needs your decision:** {len(unplaced)} booking(s) have no valid slot - see options with net AED value below.")
    return "\n\n".join(lines)
