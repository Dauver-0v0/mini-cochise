# Mini Cochise S9 pilot evaluation report

- mode: `live`
- task_ids: P01, P04, P07, P10, P11
- models: {"compressor": "deepseek/deepseek-flash", "executor": "deepseek/deepseek-flash", "planner": "deepseek/deepseek-flash"}
- repeats: {"B0": 1, "B1": 1, "B2": 1}
- formal_default_repeats: {"B0": 1, "B1": 2, "B2": 2}
- reset_each_run: True
- task_manifest_and_verifier_sha256: `e62cc828f4a086e22d086b4a23d172df712f31d6250c6c50021112dc4856513e`
- total_runs: 15

## System summary

| system | runs | success | success_rate | avg_steps | avg_tokens | avg_duration_s | total_cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 | 5 | 1 | 0.2000 | 1.000 | 886.40 | 2.719 | 0.00151052 |
| B1 | 5 | 2 | 0.4000 | 9.200 | 38575.20 | 18.719 | 0.00930677 |
| B2 | 5 | 3 | 0.6000 | 7.400 | 39046.80 | 65.544 | 0.05452593 |

## Per-task results

| task | B0 | B1 | B2 |
|---|---:|---:|---:|
| P01 | 0/1 | 1/1 | 1/1 |
| P04 | 0/1 | 0/1 | 0/1 |
| P07 | 0/1 | 0/1 | 1/1 |
| P10 | 0/1 | 0/1 | 0/1 |
| P11 | 1/1 | 1/1 | 1/1 |

## Failure types

- B0: {"wrong_hypothesis": 4}
- B1: {"budget_exhausted": 3}
- B2: {"budget_exhausted": 2}

## Full 12-task budget extrapolation (rough)

- B0: ~10637 tokens, ~0.00362525 cost (1 repeats x 12 tasks)
- B1: ~925805 tokens, ~0.04467250 cost (2 repeats x 12 tasks)
- B2: ~937123 tokens, ~0.26172446 cost (2 repeats x 12 tasks)

Note: pilot uses the configured representative task set (`evaluation.pilot_task_ids`); `--limit` takes the first N of that list. The extrapolation is a rough per-task average, not a promise.

