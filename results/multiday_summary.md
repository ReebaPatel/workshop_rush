# Generalisation: 5 different synthetic workshop days x 12 breakdowns each

Overall means (lower is better):

| method   |   cost_total_aed |   high_priority_avg_delay_min |   avg_wait_min |   max_wait_min |   high_priority_avg_wait_min |   other_avg_wait_min |   avg_delay_min |   max_delay_min |   unscheduled |   moved |   violations |
|:---------|-----------------:|------------------------------:|---------------:|---------------:|-----------------------------:|---------------------:|----------------:|----------------:|--------------:|--------:|-------------:|
| baseline |          3099.47 |                         13.21 |          37.07 |          189   |                        28.73 |                39.72 |           13.62 |          107.25 |          1.9  |    2.15 |            0 |
| agent    |          2756.97 |                          4.89 |          34.73 |          184.5 |                        20.35 |                39.33 |           11.23 |           89.5  |          1.78 |    3.42 |            0 |

- Agent cost <= baseline cost in 60 of 60 scenarios; costlier in 0.
- Constraint violations: agent 0, baseline 0.

Per-day mean cost (AED) and High-priority delay (min):

|   day |   ('cost_total_aed', 'agent') |   ('cost_total_aed', 'baseline') |   ('high_priority_avg_delay_min', 'agent') |   ('high_priority_avg_delay_min', 'baseline') |
|------:|------------------------------:|---------------------------------:|-------------------------------------------:|----------------------------------------------:|
|     1 |                        2138.7 |                           2520.5 |                                       12.1 |                                          18.1 |
|     2 |                        2788.6 |                           3105.8 |                                        4.4 |                                          20.1 |
|     3 |                        3409.4 |                           3669.2 |                                        5.2 |                                          21.3 |
|     4 |                        3101.7 |                           3110.8 |                                        0   |                                           0   |
|     5 |                        2346.5 |                           3091   |                                        2.6 |                                           6.5 |