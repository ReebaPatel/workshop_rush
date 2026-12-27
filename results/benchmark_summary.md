# Benchmark: 60 random breakdown scenarios

60 random draws covering 53 distinct disruptions (some draws repeat). The solver is single-threaded, so every rerun gives the same plans.

Mean per scenario (lower is better for every column; AED figures use the cost model in the README). wait = start minus the customer's requested time; delay = start minus the start in the plan before the breakdown:

| method   |   cost_total_aed |   cost_unplaced_aed |   cost_delay_aed |   moved |   unscheduled |   avg_wait_min |   max_wait_min |   high_priority_avg_wait_min |   other_avg_wait_min |   avg_delay_min |   max_delay_min |   high_priority_avg_delay_min |   violations |   replan_seconds |
|:---------|-----------------:|--------------------:|-----------------:|--------:|--------------:|---------------:|---------------:|-----------------------------:|---------------------:|----------------:|----------------:|------------------------------:|-------------:|-----------------:|
| baseline |          2981.08 |             2422.6  |           465.15 |    2.33 |          1.68 |          46.28 |            266 |                        32.84 |                50.65 |           15.09 |           151.5 |                         23.34 |            0 |             0    |
| agent    |          2444.97 |             2167.53 |           120.77 |    3.92 |          1.4  |          46.7  |            264 |                        13.8  |                57.71 |           14.97 |           130   |                          4.45 |            0 |             0.14 |

- Agent left fewer bookings unscheduled in 16 scenarios, the same in 43, more in 1.
- High-priority delay: agent better in 23, equal in 33, worse in 4.
- **Average AED saved per breakdown: 536** (median 10; agent cheaper in 37, equal in 23, costlier in 0; total 32,167 AED over 60 scenarios).
- Constraint violations: agent 0, baseline 0.
- Slowest agent replan: 2.3 s.