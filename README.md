# Workshop Rush: Rescue the Queue

An AI scheduling agent for a car service centre. When a service bay, a technician or a parts delivery lets the
workshop down, it proposes a revised schedule, explains every change, prices the damage **in AED**, lists bookings
it cannot place with ranked options and their net profit, drafts the customer messages, and waits for the service
manager to **approve before anything changes**. Fully offline: no API keys.

## Run it

```bash
docker compose up --build          # open http://localhost:8501
docker compose --profile tools run --rm benchmark        # 60-scenario agent vs baseline benchmark
docker compose --profile tools run --rm test             # safety tests (all plans must pass the validator)
docker compose --profile tools run --rm multiday         # benchmark on 5 different synthetic days
docker compose --profile tools run --rm regenerate-data  # rebuild the synthetic data
```

Without Docker: `pip install -r requirements.txt && streamlit run app.py`

## Live demo flow
The sidebar has three one-click **Quick scenarios**, plus **Custom disruption** controls so any bay, technician, parts delay and time can be tested.
1. **Break B2 @ 10:00.** KPI cards show cost, fleet delay, moved/unplaced and rule violations vs the baseline. Read the manager summary,
   compare before/after (orange = changed), expand the customer messages, press **Approve**.
2. Judges break another bay (custom: e.g. **B1, 10:00**): the new plan is computed from the approved plan.
3. **Break B3 (only EV bay):** no valid slot exists. Unplaceable bookings show options ranked by net AED (overtime only if it pays for itself,
   bump a lower-value job, next-day rebooking, partner workshop).
4. **Parts delay:** the late job no longer blocks its bay.
5. **EDA & features tab:** bottlenecks, utilisation heatmap, delay across the shift, per-booking features.
6. **Resilience tab:** which single failure costs the workshop most.
7. **Benchmark tab:** results, the cost-vs-moves trade-off chart and breakdown-hour sensitivity.
8. Sidebar: **Download decision audit log (CSV)** records every approve/reject with its cost and reasons.

## How it works
| File | Role |
|---|---|
| `workshop/datagen.py` | Synthetic data (prices, fleet SLAs, loyalty), 15-min standardisation, missing/conflicting-record flags (`data/data_issues.csv`) |
| `workshop/core.py` | Constraint model (OR-Tools CP-SAT), money model, baseline, independent validator, metrics |
| `workshop/explain.py` | Plain-English reasons, overtime ROI, escalation options, customer messages, manager summary |
| `workshop/benchmark.py` | Agent vs baseline over random breakdown scenarios -> `results/` |
| `workshop/eda.py` | EDA and feature engineering: bottlenecks, utilisation by hour, delay across the shift, per-booking features |
| `workshop/resilience.py` | Fails every bay/technician at several times and prices the damage |
| `app.py` | Streamlit manager console |

**Hard constraints:** bay has the needed equipment; technician has the skill and is on shift for the whole job; no overlaps in a bay or
for a technician; the same vehicle is never in two bays at once (e.g. a car booked for two jobs); jobs finish by 18:00; broken bays /
absent technicians unused; jobs wait for their parts; work already started is never touched; customers are never moved earlier than
planned (except "flexible" customers who agreed to be called in early).

**Plan styles** (the benchmark compares all four, see the trade-off chart): *Protect revenue* (default; minimises total AED lost), *Balanced*, *Fewest moves*, *Protect priority*.

**Baseline (as the brief specifies):** move each affected booking to the next compatible free slot, moving nothing else.
**The validator is separate from the solver** and re-checks every hard constraint above on every plan (0 violations in all benchmark runs).
**Reproducible:** the solver runs single-threaded with a fixed seed, so the same disruption always gives the same plan.
**Approval safety:** if the optimiser fails or its plan breaks any rule, the app falls back to the baseline plan and re-validates it;
if even that fails, the Approve button is disabled. The approve action itself also re-runs the validator and refuses (and logs the
refusal) if the plan is unsafe or breaks a rule, so approval never depends on the button state alone. Automated tests (`tests/test_regression.py`) check this, plus 40 random
breakdowns, 15 approve-then-second-failure sequences, the no-valid-slot case, that a double-booked vehicle is never in two bays
at once (and that the validator catches it if it were), and that replanning is reproducible.

## Money model (ALL numbers are assumptions, change them in `workshop/core.py` / `datagen.py`)
- Job prices AED 250 (oil change) to AED 4,500 (heavy-vehicle suspension); gross margin 40%.
- A job not served today costs: its margin + AED 100 goodwill (+ 8 hours of SLA exposure for fleet customers).
- Fleet customers (High priority) pay SLA penalties of AED 150-300 per hour after 30 min grace; retail customers cost AED 40/hour after 45 min.
- Re-contacting a customer costs AED 40. Overtime is paid at 1.5x the technician's hourly rate (AED 55-90).
- Next-day rebooking: 80% of customers accept.
- Overtime and bump options are priced as *net value vs losing the job*; the best is badged **Recommended**, the rest **Worth considering** or **Not worth it**.
- The same cost model scores the agent and the baseline, so the comparison is like for like.

## Other assumptions
- Day is 08:00-18:00 in 15-minute slots; online bookings finish by 17:00; a job occupies one bay and one technician for its full duration.
- A breakdown makes the bay unusable from the stated time to close; a job in progress on it must restart.
- Two time measures, over the bookings still placed: **wait** = start minus the customer's requested time (what the customer
  experiences); **delay** = start minus the start in the plan before the breakdown (the extra waiting the replan causes).
- Data is synthetic: 5 bays (B3 = only EV bay, B4 = only heavy bay), 5 technicians, 20 bookings.

## Results (`results/benchmark_summary.md`, 60 random breakdowns covering 53 distinct disruptions, mean per breakdown)
| | Baseline | Agent |
|---|---|---|
| Total cost of disruption (AED) | 2,981 | 2,445 |
| Fleet/High-priority avg delay vs previous plan (min) | 23.3 | 4.5 |
| Average wait from requested time (min) | 46.3 | 46.7 |
| Longest wait from requested time (min) | 266 | 264 |
| &nbsp;&nbsp;Fleet/High-priority avg wait (min) | 32.8 | 13.8 |
| &nbsp;&nbsp;Medium/Low-priority avg wait (min) | 50.7 | 57.7 |
| Average / longest delay vs previous plan (min) | 15.1 / 151.5 | 15.0 / 130 |
| Bookings left unscheduled | 1.68 | 1.40 |
| Constraint violations | 0 | 0 |
| Bookings moved | 2.3 | 3.9 |
| Replan time (s) | ~0 | 0.14 (max 2.5) |

The agent saved AED 536 per breakdown on average (AED 32,167 over 60 scenarios) and was never costlier than the baseline. The median saving
is small (AED 10) because in many scenarios the loss is unavoidable (e.g. the only EV bay fails), so most of the value comes from the
hard cases. Honest trade-off: the agent moves more bookings (3.9 vs 2.3) to protect fleet customers. The trade-off chart (`results/pareto.csv`) shows it:
baseline 2.3 moves / AED 2,981; fewest-moves style 2.8 / 2,825; protect-revenue style 3.9 / 2,445. In 1 of 60 scenarios the agent left one
more booking unscheduled than the baseline because that plan cost less in AED overall.
Average wait from the requested time is about the same (46.7 vs 46.3 min): the agent moves waiting from fleet customers, who carry SLA
penalties (13.8 vs 32.8 min), to retail customers (57.7 vs 50.7 min), and it places more bookings, which run late and count in the
average. On the bookings both methods place, the agent's average wait is slightly lower. The slowest benchmark replan took 2.5 s; if a very
hard case ever reached the app's 6 s time limit, the plan would still be valid (checked by the validator) but not proven optimal, and the UI says so.

**Resilience (`results/resilience.csv`):** the only heavy-vehicle bay (B4) costs about AED 6,300 per outage even with the best replan; the only EV bay (B3) about AED 3,300.
Ordinary bays cost AED 240-310. Insight for the owner: redundancy for scarce equipment pays back far faster than for ordinary bays.
Technician absences are where replanning pays most: across all 15 technician failures the agent's total cost was AED 16,961 vs 42,256
for the baseline (60% lower); for B3/B4 failures nothing can be saved, so agent and baseline cost the same.

## Generalisation (`results/multiday_summary.md`)
Repeated on 5 different synthetic workshop days x 12 breakdowns: the agent's cost was no higher than the baseline's in 60 of 60 scenarios
(mean AED 2,757 vs 3,099), fleet/High-priority delay 4.9 vs 13.2 min, average wait from requested time 34.7 vs 37.1 min
(fleet 20.4 vs 28.7), 0 violations, 3.4 vs 2.2 bookings moved. The app reports average and longest wait and delay for every replan.

## Limitations / future work
Escalation options (overtime, bump, rebook, partner referral) are recommendations priced in AED; the manager carries them out, the app does not execute them.
They are worked out per booking, as alternatives: two unplaced bookings can point at the same free or overtime slot, so the manager picks one option per slot (the app says so).
The solver minimises the same AED cost model the report uses, but per-slot penalties are rounded, a small tie-break keeps bookings in their
bay, and it stops within 5 AED of the proven optimum; it does not guarantee the exact lowest reported figure in every case
(in all 120 benchmark scenarios it was never costlier than the baseline).
Single-day horizon; no travel or parts-logistics model; messages are drafted, not sent; cost figures are assumptions, not measured data.
Planned: optional local LLM (e.g. Ollama) as a natural-language "what if" front end that only sets solver parameters, so plans stay verifiable.
