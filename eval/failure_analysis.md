# S9 formal evaluation failure analysis

## Setup

- 12 tasks, 60 live runs: B0 ×12, B1 ×24, B2 ×24.
- Same model for every role: `deepseek/deepseek-flash` (planner, executor,
  compressor). No model difference is mixed into the B1/B2 comparison.
- Live mode reset the shared lab before every B1/B2 run.
- Task manifest and verifier files were unchanged. The `results.csv` rows match
  a fresh `analyze logs/eval/formal` export exactly (60 rows).

## Outcomes

| system | runs | success | success_rate | avg_steps | avg_tokens | avg_duration_s | total_cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 | 12 | 1 | 0.0833 | 1.000 | 752.75 | 1.944 | 0.00253376 |
| B1 | 24 | 11 | 0.4583 | 9.750 | 37786.96 | 23.926 | 0.04832462 |
| B2 | 24 | 8 | 0.3333 | 9.292 | 51854.08 | 94.639 | 0.36211378 |

Per-task success counts:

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

## Failure causes

### B0

11/12 runs failed with `verifier_rejected`. B0 has one model call and no tool
observations, so it only passed P11, whose answer is fully determined by the
scope rule in the task input. Its failures are classified as `wrong_hypothesis`
because the single-shot answer was rejected by the verifier; this is expected
for a no-tool lower bound.

### B1

11/24 succeeded. All 13 failures were budget exhaustion:

- 12 stopped at `max_total_steps`;
- 1 stopped at the run token budget.

B1 solved P01, P06, P11 and P12 in both repetitions, and solved P02, P04 and
P10 once. It failed both repetitions of P03, P05, P07, P08 and P09. The flat
loop was effective when the next HTTP/curl action was clear, but ran out of
steps on tasks requiring deeper multi-stage pivoting.

### B2

8/24 succeeded. It solved P01, P02, P11 and P12 in both repetitions, and failed
all of P03–P10. Its 16 failures split into:

- 10 `budget_exhausted`;
- 4 `max_planner_rounds` (classified as `budget_exhausted`);
- 2 `planning_loop`.

Evidence from the B2 traces:

- P04, first run: 10 tool calls, all focused on login/session setup; the
  execution-injection step was reached too late, and the run ended at the
  10-step limit.
- P06, first run: 15 tool calls, with repeated reads of `auth_index.html` and
  `exec3_resp.txt`; the upload/webshell step did not complete. B1 passed P06
  twice.
- P10, first run: 18 tool calls, 10 of them related to login/session handling,
  two rejected candidate tokens (`token hash mismatch`), and no completed
  Audit API chain.
- B2 spent 103 `context_compaction` calls across 24 runs. With
  `compression_token_threshold: 100`, compaction consumed about 311,854 tokens
  (25.1% of B2 tokens) and $0.107 of the $0.362 B2 cost. This compression
  configuration is a material part of B2's measured overhead.
- B2 averaged 51,854 tokens and 94.6 s per run, versus 37,787 tokens and 23.9 s
  for B1. Its total cost was about 7.5× B1.

The B1/B2 model was identical, so the gap is attributable to the system
architecture/configuration, not to a model substitution. B2's pilot pass on P07
was not stable: formal evaluation got 0/2 on P07.

Because B2 did not beat B1 on the formal task set, this is recorded as a
negative architecture result. Tasks and verifiers were not changed after seeing
the results. A later ablation (for example, a larger compression threshold or
different planner-round budget) should be run as a separate experiment rather
than silently replacing this frozen result.
