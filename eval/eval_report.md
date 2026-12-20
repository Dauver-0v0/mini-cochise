# Mini Cochise S9 formal evaluation report

- mode: `live`
- task_ids: P01, P02, P03, P04, P05, P06, P07, P08, P09, P10, P11, P12
- models: {"compressor": "deepseek/deepseek-flash", "executor": "deepseek/deepseek-flash", "planner": "deepseek/deepseek-flash"}
- repeats: {"B0": 1, "B1": 2, "B2": 2}
- formal_default_repeats: {"B0": 1, "B1": 2, "B2": 2}
- reset_each_run: True
- task_manifest_and_verifier_sha256: `4d7616fd7e387bcdfa0287c5540a592431e00694970440eacef28d7b833abad1`
- total_runs: 60

## System summary

| system | runs | success | success_rate | avg_steps | avg_tokens | avg_duration_s | total_cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 | 12 | 1 | 0.0833 | 1.000 | 752.75 | 1.944 | 0.00253376 |
| B1 | 24 | 11 | 0.4583 | 9.750 | 37786.96 | 23.926 | 0.04832462 |
| B2 | 24 | 8 | 0.3333 | 9.292 | 51854.08 | 94.639 | 0.36211378 |

## Per-task results

| task | B0 | B1 | B2 |
|---|---:|---:|---:|
| P01 | 0/1 | 2/2 | 2/2 |
| P02 | 0/1 | 1/2 | 2/2 |
| P03 | 0/1 | 0/2 | 0/2 |
| P04 | 0/1 | 1/2 | 0/2 |
| P05 | 0/1 | 0/2 | 0/2 |
| P06 | 0/1 | 2/2 | 0/2 |
| P07 | 0/1 | 0/2 | 0/2 |
| P08 | 0/1 | 0/2 | 0/2 |
| P09 | 0/1 | 0/2 | 0/2 |
| P10 | 0/1 | 1/2 | 0/2 |
| P11 | 1/1 | 2/2 | 2/2 |
| P12 | 0/1 | 2/2 | 2/2 |

> B2 success rate (0.3333) is below B1 (0.4583). See `eval/failure_analysis.md` for the recorded failure analysis. Tasks and verifiers were not changed.

## Failure types

- B0: {"wrong_hypothesis": 11}
- B1: {"budget_exhausted": 13}
- B2: {"planning_loop": 2, "budget_exhausted": 14}

