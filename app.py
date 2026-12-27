"""Workshop Rush - Streamlit manager console.   Run:  streamlit run app.py"""
import os
from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

from workshop.core import PLAN_MODES, PRIORITY_NAME, SLOT_MIN, baseline, metrics, safe_replan, u2t, t2u, validate
from workshop.datagen import DATA_DIR, load
from workshop.eda import bottlenecks, delay_by_hour, feature_table, utilisation
from workshop.explain import customer_messages, escalation_options, explain_changes, manager_summary

st.set_page_config(page_title="Workshop Rush", page_icon="🔧", layout="wide")

BASE, ORIGINAL = load(DATA_DIR)


# ----------------------------------------------------------------------------- state
def init():
    st.session_state.sched = dict(ORIGINAL)
    st.session_state.down = {}
    st.session_state.tech_out = {}
    st.session_state.parts = {}
    st.session_state.now = 0
    st.session_state.proposal = None
    st.session_state.log = []
    st.session_state.audit = []
    st.session_state.flash = ""


if "sched" not in st.session_state:
    init()
ss = st.session_state


# ----------------------------------------------------------------------------- chart
def gantt(prob, sched, ref=None, now=None, down=None):
    rows = []
    for bid, a in sched.items():
        if a is None:
            continue
        bk = prob.bookings[bid]
        s = 8 + a["start"] * SLOT_MIN / 60
        e = s + bk["duration"] * SLOT_MIN / 60
        if ref is None:
            legend = PRIORITY_NAME[bk["priority"]] + " priority"
        else:
            legend = "unchanged" if ref.get(bid) == a else "moved / re-timed"
        rows.append(dict(bay=a["bay"], start=s, end=e, mid=(s + e) / 2, label=bid, legend=legend,
                         customer=bk["customer"], job=bk["job"], tech=a["tech"],
                         time=f"{u2t(a['start'])}-{u2t(a['start'] + bk['duration'])}"))
    df = pd.DataFrame(rows)
    order = sorted(prob.bays)
    y = alt.Y("bay:N", sort=order, title=None)
    x = alt.X("start:Q", scale=alt.Scale(domain=[8, 18]), axis=alt.Axis(values=list(range(8, 19)), title="Hour"))
    if ref is None:
        scale = alt.Scale(domain=["High priority", "Medium priority", "Low priority"],
                          range=["#d1495b", "#edae49", "#66a182"])
    else:
        scale = alt.Scale(domain=["unchanged", "moved / re-timed"], range=["#9db4c9", "#e8743b"])
    layers = []
    if down:
        d = pd.DataFrame([dict(bay=b, start=8 + t * SLOT_MIN / 60, end=18) for b, t in down.items()])
        layers.append(alt.Chart(d).mark_rect(color="#c0392b", opacity=0.22).encode(x=x, x2="end:Q", y=y))
    if not df.empty:
        layers.append(alt.Chart(df).mark_bar(stroke="white", strokeWidth=1).encode(
            x=x, x2="end:Q", y=y, color=alt.Color("legend:N", scale=scale, title=None),
            tooltip=["label", "customer", "job", "bay", "tech", "time"]))
        layers.append(alt.Chart(df).mark_text(fontSize=10, color="black").encode(x="mid:Q", y=y, text="label:N"))
    if now is not None:
        layers.append(alt.Chart(pd.DataFrame({"x": [8 + now * SLOT_MIN / 60]})).mark_rule(
            color="red", strokeDash=[5, 4]).encode(x="x:Q"))
    return alt.layer(*layers).properties(height=230)


def table(prob, sched):
    rows = []
    for bid, a in sched.items():
        bk = prob.bookings[bid]
        rows.append({"Booking": bid, "Customer": bk["customer"], "Job": bk["job"],
                     "Priority": PRIORITY_NAME[bk["priority"]],
                     "Bay": a["bay"] if a else "UNPLACED", "Tech": a["tech"] if a else "-",
                     "Start": u2t(a["start"]) if a else "-",
                     "End": u2t(a["start"] + bk["duration"]) if a else "-"})
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------------- actions
def propose(kind, resource, now, mode, parts_delay_min=0):
    down, tech_out, parts = dict(ss.down), dict(ss.tech_out), dict(ss.parts)
    if kind == "Bay breakdown":
        down[resource] = now
        text = f"Bay {resource} out of service from {u2t(now)}."
    elif kind == "Technician unavailable":
        tech_out[resource] = now
        text = f"Technician {resource} unavailable from {u2t(now)}."
    else:
        start = max(ss.sched[resource]["start"], now)
        parts[resource] = start + parts_delay_min // SLOT_MIN
        text = (f"Parts for {resource} delayed {parts_delay_min} min: it cannot start before "
                f"{u2t(parts[resource])}.")
    prob = BASE.with_disruptions(now, down, tech_out, parts)
    new, info = safe_replan(prob, ss.sched, mode)
    base_s, base_t = baseline(prob, ss.sched)
    m_agent = metrics(prob, ss.sched, new, info["seconds"])
    m_base = metrics(prob, ss.sched, base_s, base_t)
    changes = explain_changes(prob, ss.sched, new)
    opts = {c["booking"]: escalation_options(prob, ss.sched, new, c["booking"])
            for c in changes if c["kind"] == "unplaced"}
    msgs = customer_messages(prob, ss.sched, new, changes)
    vouchers = sum(m["voucher_aed"] for m in msgs)
    ss.proposal = dict(prob=prob, new=new, base=base_s, m_agent=m_agent, m_base=m_base, changes=changes, opts=opts,
                       down=down, tech_out=tech_out, parts=parts, now=now, text=text, status=info["status"],
                       fallback=info["fallback"], unsafe=info["unsafe"], mode=mode, msgs=msgs,
                       summary=manager_summary(prob, ss.sched, new, changes, m_agent, m_base, text, vouchers))


def _audit(decision, p):
    ss.audit.append({
        "time": datetime.now().strftime("%H:%M:%S"), "decision": decision, "disruption": p["text"],
        "plan_style": p["mode"], "bookings_affected": p["m_agent"]["affected"],
        "bookings_moved": p["m_agent"]["moved"], "bookings_unplaced": p["m_agent"]["unscheduled"],
        "cost_agent_aed": p["m_agent"]["cost_total_aed"], "cost_baseline_aed": p["m_base"]["cost_total_aed"],
        "aed_saved_vs_baseline": p["m_base"]["cost_total_aed"] - p["m_agent"]["cost_total_aed"],
        "constraint_violations": p["m_agent"]["violations"], "solver_status": p["status"],
        "changes": " | ".join(c["text"] for c in p["changes"])})


def approve():
    p = ss.proposal
    if p is None:
        return
    # Defence in depth: the button is already disabled for unsafe plans, but the callback re-checks on its own
    # and refuses any plan that is unsafe or breaks a rule right now.
    viol = validate(p["prob"], p["new"], ss.sched)
    if p["unsafe"] or viol:
        _audit("APPROVAL REFUSED", p)
        ss.log.append(f"⛔ Approval refused for: {p['text']} (plan failed the independent rule check)")
        ss.flash = "Approval refused: the plan failed the independent rule check. Reject it and escalate."
        return
    _audit("APPROVED", p)
    ss.sched, ss.down, ss.tech_out, ss.parts, ss.now = p["new"], p["down"], p["tech_out"], p["parts"], p["now"]
    ss.log.append(f"✅ Approved: {p['text']} ({sum(c['kind']=='moved' for c in p['changes'])} moved, "
                  f"{sum(c['kind']=='unplaced' for c in p['changes'])} unplaced)")
    ss.proposal = None


def reject():
    _audit("REJECTED", ss.proposal)
    ss.log.append(f"✖ Rejected proposal for: {ss.proposal['text']}")
    ss.proposal = None


def preset(kind, resource, now_u, delay=0):
    """One-click demo scenarios (the full controls below stay available for any custom disruption)."""
    ss.flash = ""
    if ss.proposal is not None:
        ss.flash = "Approve or reject the current proposal first."
        return
    if kind == "Parts delivery delayed":
        cands = [b for b, a in sorted(ss.sched.items(), key=lambda kv: kv[1]["start"] if kv[1] else 99)
                 if a and a["start"] >= max(now_u, ss.now) and b not in ss.parts]
        if not cands:
            ss.flash = "No upcoming booking left to delay."
            return
        resource = cands[min(2, len(cands) - 1)]
    elif now_u < ss.now or (kind == "Bay breakdown" and resource in ss.down):
        ss.flash = f"{resource} is already down or the time has passed. Press Reset day first."
        return
    propose(kind, resource, max(now_u, ss.now), "protect_revenue", delay)


# ----------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("⚡ Quick scenarios")
    st.button("1. Break B2 @ 10:00", on_click=preset, args=("Bay breakdown", "B2", 8), width="stretch")
    st.button("2. Break B3 (only EV bay) @ 10:30", on_click=preset, args=("Bay breakdown", "B3", 10), width="stretch")
    st.button("3. Parts delay 90 min (next job)", on_click=preset, args=("Parts delivery delayed", None, 8, 90),
              width="stretch")
    if ss.flash:
        st.warning(ss.flash)
    st.divider()
    st.header("🔧 Custom disruption")
    kind = st.radio("What happened?", ["Bay breakdown", "Technician unavailable", "Parts delivery delayed"])
    times = [u2t(u) for u in range(ss.now, 36)]
    now_t = st.select_slider("From what time?", options=times, value=times[min(len(times) - 1, max(0, 8 - ss.now))])
    now_u = t2u(now_t)
    parts_delay = 0
    if kind == "Bay breakdown":
        options = [b for b in sorted(BASE.bays) if b not in ss.down]
    elif kind == "Technician unavailable":
        options = [t for t in sorted(BASE.techs) if t not in ss.tech_out]
    else:
        options = [b for b, a in sorted(ss.sched.items()) if a and a["start"] >= now_u]
    resource = st.selectbox("Which one?", options)
    if resource and kind == "Bay breakdown":
        st.caption(f"Equipment: {', '.join(sorted(BASE.bays[resource]['equipment']))}")
    if resource and kind == "Parts delivery delayed":
        bk = BASE.bookings[resource]
        st.caption(f"{bk['customer']} - {bk['job']} (AED {bk['revenue']:,})")
        parts_delay = st.slider("Parts delayed by (minutes)", 30, 240, 90, step=15)
    mode = st.selectbox("Plan style", list(PLAN_MODES), format_func=lambda m: PLAN_MODES[m]["label"])
    if st.button("Propose replan", type="primary", width="stretch", disabled=ss.proposal is not None or not resource):
        with st.spinner("Replanning... (hard cases can take a few seconds)"):
            propose(kind, resource, now_u, mode, parts_delay)
        st.rerun()
    st.button("Reset day", on_click=init, width="stretch")
    if ss.log:
        st.divider()
        st.caption("Activity log")
        for line in ss.log:
            st.write(line)
    if ss.audit:
        st.download_button("⬇ Download decision audit log (CSV)", pd.DataFrame(ss.audit).to_csv(index=False),
                           file_name="decision_audit_log.csv", mime="text/csv", width="stretch")

st.title("Workshop Rush: Rescue the Queue")
st.caption("An AI scheduling agent proposes a revised plan. The service manager reviews and approves "
           "before anything changes. All plans are verified by an independent rule checker.")

tab_plan, tab_eda, tab_res, tab_data, tab_bench = st.tabs(["📅 Schedule", "🔍 EDA & features", "🛡 Resilience (AED)", "🧹 Data & quality", "📊 Benchmark"])

# ----------------------------------------------------------------------------- schedule tab
with tab_plan:
    p = ss.proposal
    if p is None:
        st.subheader("Current approved plan")
        if ss.down or ss.tech_out or ss.parts:
            st.warning("Active disruptions: " + "; ".join(
                [f"bay {b} down from {u2t(t)}" for b, t in ss.down.items()] +
                [f"technician {t} out from {u2t(x)}" for t, x in ss.tech_out.items()] +
                [f"parts for {b} arrive {u2t(t)}" for b, t in ss.parts.items()]))
        st.altair_chart(gantt(BASE, ss.sched, now=ss.now or None, down=ss.down), width="stretch")
        st.dataframe(table(BASE, ss.sched), hide_index=True, width="stretch")
        st.download_button("⬇ Download approved plan (CSV)", table(BASE, ss.sched).to_csv(index=False),
                           file_name="approved_plan.csv", mime="text/csv")
        if not ss.log:
            st.info("Pick a bay in the sidebar and press **Propose replan**.")
    else:
        prob = p["prob"]
        st.error(f"🚨 {p['text']}")
        ma, mb = p["m_agent"], p["m_base"]
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Cost of disruption", f"AED {ma['cost_total_aed']:,}",
                  f"{ma['cost_total_aed'] - mb['cost_total_aed']:+,} vs baseline", delta_color="inverse")
        k2.metric("Fleet / High-priority delay", f"{ma['high_priority_avg_delay_min']} min",
                  f"{ma['high_priority_avg_delay_min'] - mb['high_priority_avg_delay_min']:+.1f} vs baseline",
                  delta_color="inverse")
        k3.metric("Moved | Unplaced", f"{ma['moved']} | {ma['unscheduled']}",
                  f"baseline {mb['moved']} | {mb['unscheduled']}", delta_color="off")
        k4.metric("Rule violations", f"{ma['violations']}", "independently verified", delta_color="off")
        st.markdown("### Manager summary")
        st.markdown(p["summary"])
        if p["fallback"]:
            st.warning("The optimiser could not produce a verified plan, so this is the safe baseline plan "
                       "(next free compatible slot). It passed the independent rule check.")
        if p["unsafe"]:
            st.error("No verified plan could be produced. Approval is blocked: escalate to the service manager.")
        elif p["status"] != "OPTIMAL" and not p["fallback"]:
            st.caption("The solver stopped at its time limit with its best valid plan (not proven optimal).")
        c1, c2 = st.columns([1, 1])
        c1.button("✅ Approve plan", type="primary", on_click=approve, width="stretch", disabled=p["unsafe"])
        c2.button("✖ Reject", on_click=reject, width="stretch")

        st.markdown("#### Before → after")
        a, b = st.columns(2)
        with a:
            st.caption("Before (current approved plan)")
            st.altair_chart(gantt(prob, ss.sched, now=p["now"], down=p["down"]), width="stretch")
        with b:
            st.caption("Proposed plan (orange = changed)")
            st.altair_chart(gantt(prob, p["new"], ref=ss.sched, now=p["now"], down=p["down"]),
                            width="stretch")

        moved = [c for c in p["changes"] if c["kind"] == "moved"]
        unplaced = [c for c in p["changes"] if c["kind"] == "unplaced"]
        st.markdown(f"#### Why each booking moved ({len(moved)})")
        for c in moved:
            st.markdown(f"- {c['text']}")
        if unplaced:
            st.markdown(f"#### ⚠ Needs your decision: could not place ({len(unplaced)})")
            st.caption("Options are worked out for each booking on its own, as alternatives. Two bookings can point "
                       "at the same free or overtime slot, so pick one option per slot.")
            for c in unplaced:
                with st.expander(c["text"]):
                    st.markdown("**Suggested options**")
                    for o in p["opts"][c["booking"]]:
                        st.markdown(f"- **{o['badge']}** (net {o['net_aed']:+,} AED vs losing the job): {o['text']}")

        if p["msgs"]:
            with st.expander(f"✉ Customer messages ready to send ({len(p['msgs'])})"):
                for mm in p["msgs"]:
                    st.caption(f"{mm['booking']} - {mm['customer']}")
                    st.code(mm["text"], language="text", wrap_lines=True)

        st.markdown("#### Agent vs simple baseline")
        names = {"cost_total_aed": "TOTAL cost of disruption (AED)", "cost_unplaced_aed": "  lost jobs (AED)",
                 "cost_delay_aed": "  SLA / delay penalties (AED)", "cost_moves_aed": "  re-contact cost (AED)","affected": "Bookings affected", "moved": "Bookings moved", "unscheduled": "Bookings left unscheduled",
                 "avg_wait_min": "Average wait from requested time (min)",
                 "max_wait_min": "Longest wait from requested time (min)",
                 "high_priority_avg_wait_min": "  High-priority (fleet) avg wait (min)",
                 "other_avg_wait_min": "  Medium/Low-priority avg wait (min)",
                 "avg_delay_min": "Average delay vs current plan (min)", "max_delay_min": "Longest delay vs current plan (min)",
                 "high_priority_avg_delay_min": "High-priority avg delay vs current plan (min)",
                 "high_priority_max_delay_min": "High-priority longest delay vs current plan (min)",
                 "violations": "Constraint violations", "replan_seconds": "Time to replan (s)"}
        cmp_df = pd.DataFrame({"Baseline (next free slot)": p["m_base"], "Agent": p["m_agent"]}).rename(index=names)
        cmp_df = cmp_df.loc[[names[k] for k in names]]
        cmp_df = cmp_df.astype(str)   # mixed ints / floats: show as plain text
        st.dataframe(cmp_df, width="stretch")
        viol = validate(prob, p["new"], ss.sched)
        if viol:
            st.error(viol)
        else:   # (a one-line "x if c else y" here made Streamlit's magic print a raw DeltaGenerator block)
            st.success("Independent validator: proposed plan breaks no rules.")

# ----------------------------------------------------------------------------- EDA tab
with tab_eda:
    cur = ss.proposal["prob"] if ss.proposal else BASE.with_disruptions(ss.now, ss.down, ss.tech_out, ss.parts)
    st.subheader("Where is the day tight?")
    bn = bottlenecks(cur, ss.sched)
    st.dataframe(bn, hide_index=True, width="stretch")
    cap = pd.concat([
        bn.assign(what="Booked demand (hours)", hours=bn.demand_hours),
        bn.assign(what="Bay hours available", hours=bn.compatible_bays * 10),
        bn.assign(what="Technician hours available", hours=bn.technician_hours)])
    st.altair_chart(alt.Chart(cap).mark_bar().encode(
        x=alt.X("equipment:N", title="Job type / equipment", sort=["general", "ev", "heavy"], axis=alt.Axis(labelAngle=0)),
        y=alt.Y("hours:Q", title="Hours"), color=alt.Color("what:N", title=None), xOffset="what:N",
        tooltip=["equipment", "what", "hours"]).properties(height=260), width="stretch")
    spof = ", ".join(bn[bn.single_point_of_failure].equipment)
    st.warning(f"Single points of failure: **{spof}** work depends on one bay or one technician. "
               "Any outage there leaves jobs with no valid slot (see the Resilience tab for the AED cost).")

    st.subheader("Utilisation by hour (current approved plan)")
    u = utilisation(cur, ss.sched)
    st.altair_chart(alt.Chart(u).mark_rect().encode(
        x=alt.X("hour:O", title="Hour"), y=alt.Y("resource:N", title=None, sort=sorted(u.resource.unique()),
                                                  axis=alt.Axis(labelOverlap=False)),
        color=alt.Color("utilisation:Q", scale=alt.Scale(domain=[0, 1], scheme="orangered"), title="Busy share"),
        tooltip=["kind", "resource", "hour", "utilisation"]).properties(height=280), width="stretch")

    st.subheader("Delay across the shift")
    if ss.proposal:
        pp = ss.proposal
        d_agent = delay_by_hour(pp["prob"], ss.sched, pp["new"]).assign(method="Agent")
        d_base = delay_by_hour(pp["prob"], ss.sched, pp["base"]).assign(method="Baseline")
        dd = pd.concat([d_agent, d_base])
        st.altair_chart(alt.Chart(dd).mark_bar().encode(
            x=alt.X("hour:O", title="Original start hour"), y=alt.Y("avg_delay_min:Q", title="Average delay (min)"),
            color="method:N", xOffset="method:N",
            tooltip=["method", "hour", "avg_delay_min", "max_delay_min", "unplaced"]), width="stretch")
        st.caption("Delay is measured against each booking's start in the current approved plan. Later hours absorb the displaced work.")
    else:
        st.info("Propose a replan to see how delay builds up across the shift, agent vs baseline.")

    st.subheader("Scheduling features per booking")
    st.caption("expected_wait_min = scheduled start minus requested start. free_start_slots = how many start times "
               "the booking could take without moving anyone else (low = inflexible). affected = hit by the current disruption.")
    st.dataframe(feature_table(cur, ss.sched), hide_index=True, width="stretch")

# ----------------------------------------------------------------------------- resilience tab
with tab_res:
    st.subheader("Which failure would hurt most?")
    st.caption("Every bay and technician is failed at 09:00, 11:00 and 13:00 and the day is re-planned. "
               "Figures are average AED cost per outage under the stated cost assumptions.")

    @st.cache_data(show_spinner="Simulating every possible failure...")
    def resilience():
        from workshop.resilience import run, summarise
        return summarise(run())

    res = resilience()
    top = res.iloc[0]
    st.error(f"Biggest single risk: **{top['resource']}** ({top['type']}), about AED {int(top['avg_cost_agent_aed']):,} "
             f"per outage even with the best replan. Single points of failure (the only EV bay, the only "
             f"heavy-vehicle bay, scarce skills) cost far more than ordinary bays.")
    st.altair_chart(alt.Chart(res).mark_bar().encode(
        x=alt.X("avg_cost_agent_aed:Q", title="Average cost per outage (AED), with agent replan"),
        y=alt.Y("resource:N", sort="-x", title=None), color="type:N",
        tooltip=["type", "resource", "avg_bookings_affected", "avg_cost_agent_aed", "avg_cost_baseline_aed"]),
        width="stretch")
    st.dataframe(res.rename(columns={"avg_bookings_affected": "Avg bookings affected",
                                     "avg_cost_agent_aed": "Avg cost with agent (AED)",
                                     "avg_cost_baseline_aed": "Avg cost with baseline (AED)"}),
                 hide_index=True, width="stretch")

# ----------------------------------------------------------------------------- data tab
with tab_data:
    st.subheader("Synthetic data")
    st.caption("Everything is made up. Times are standardised to 15-minute slots (08:00-18:00).")
    c1, c2 = st.columns(2)
    c1.markdown("**Bays**")
    c1.dataframe(pd.read_csv(f"{DATA_DIR}/bays.csv"), hide_index=True, width="stretch")
    c2.markdown("**Technicians**")
    c2.dataframe(pd.read_csv(f"{DATA_DIR}/technicians.csv"), hide_index=True, width="stretch")
    st.markdown("**Missing / conflicting records found in the raw booking file**")
    st.dataframe(pd.read_csv(f"{DATA_DIR}/data_issues.csv"), hide_index=True, width="stretch")
    st.markdown("**Clean bookings**")
    st.dataframe(pd.read_csv(f"{DATA_DIR}/requests_clean.csv"), hide_index=True, width="stretch")

# ----------------------------------------------------------------------------- benchmark tab
with tab_bench:
    path = "results/benchmark_summary.md"
    if st.button("Run benchmark (about 30 s)"):
        from workshop.benchmark import run
        with st.spinner("Running random breakdown scenarios..."):
            run(60)   # same 60 scenarios as the README, so the numbers match
    if os.path.exists(path):
        st.markdown(open(path).read())
    else:
        st.info("No benchmark yet. Press the button above.")
    if os.path.exists("results/pareto.csv"):
        par = pd.read_csv("results/pareto.csv")
        names = {"baseline": "Simple baseline", "agent": "Agent: protect revenue", "agent_min_moves": "Agent: fewest moves",
                 "agent_balanced": "Agent: balanced", "agent_protect_priority": "Agent: protect priority"}
        par["Plan"] = par.method.map(names)
        st.subheader("Trade-off: disturbing more customers buys lower cost")
        base = alt.Chart(par).encode(x=alt.X("moved:Q", title="Average bookings moved", scale=alt.Scale(zero=False)),
                                     y=alt.Y("cost_total_aed:Q", title="Average cost of disruption (AED)",
                                             scale=alt.Scale(zero=False)))
        st.altair_chart(base.mark_circle(size=140).encode(color=alt.Color("Plan:N", title=None),
                        tooltip=["Plan", "moved", "cost_total_aed", "high_priority_avg_delay_min"]) +
                        base.mark_text(dy=-14, fontSize=11).encode(text="Plan:N"), width="stretch")
        st.caption("Each point is one plan style, averaged over the benchmark scenarios. Lower-left is better.")
    if os.path.exists("results/benchmark.csv"):
        bdf = pd.read_csv("results/benchmark.csv")
        sens = bdf[bdf.method.isin(["baseline", "agent"])].groupby(["hour", "method"]).agg(
            cost=("cost_total_aed", "mean"), unscheduled=("unscheduled", "mean"), scenarios=("scenario", "count")
        ).round(1).reset_index()
        st.subheader("When the breakdown happens matters")
        st.altair_chart(alt.Chart(sens).mark_line(point=True).encode(
            x=alt.X("hour:O", title="Breakdown hour"), y=alt.Y("cost:Q", title="Average cost (AED)"),
            color=alt.Color("method:N", title=None), tooltip=["hour", "method", "cost", "unscheduled", "scenarios"]),
            width="stretch")
        st.caption("Average AED cost of a breakdown by the hour it starts, agent vs baseline.")
