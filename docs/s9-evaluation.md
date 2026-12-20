# S9 Evaluation (B0 / B1 / B2)

## Systems

All three systems load the same frozen `tasks/manifest.json`, use the same
deterministic `verifier`, and write `Event` JSONL records through `EventLogger`.

- **B0** (`evaluation.run_b0`): one LLM call, no tool registry, no loop. The raw
  final answer is passed to the task verifier.
- **B1** (`evaluation.run_b1`): flat ReAct loop. The model returns either
  `{"tool": "...", "args": {...}}` or `{"final": "..."}`. Tools come from the
  same `ToolRegistry`; the conversation keeps raw observations. There is no
  Planner, KnowledgeBase, or Compressor.
- **B2** (`evaluation.run_b2`): the existing Mini Cochise controller with
  Planner, Executor, KnowledgeBase, compression, budgets and verifier.

B0 and B1 use the `EXECUTOR_MODEL` provider role for their single-agent calls.
B2 uses `PLANNER_MODEL`, `EXECUTOR_MODEL`, and `COMPRESSOR_MODEL`.

## Tasks and repeats

- Pilot command:

  ```powershell
  uv run python -m mini_cochise.cli eval --config configs/eval.yaml --limit 5 --pilot --live
  ```

  Pilot uses the configured representative five-task set
  `[P01, P04, P07, P10, P11]` (easy/medium/hard, report/token/behavior
  verifiers); `--limit N` takes the first N of that list. Pilot defaults to one
  run per system per task (15 runs total). Output is
  `eval/pilot_results.csv`, `eval/pilot_report.md`, `eval/pilot_meta.json`, and
  `logs/eval/pilot/<run_id>.jsonl`.

- Formal command:

  ```powershell
  uv run python -m mini_cochise.cli eval --config configs/eval.yaml --live
  ```

  Formal default repeats are B0 ×1, B1 ×2, B2 ×2 (60 runs for 12 tasks). The
  repeat counts and the full manifest/verifier fingerprint are recorded in the
  metadata and report. If repeats are reduced, the actual numbers stay in
  `eval_meta.json` and `eval_report.md`.

- Offline smoke:

  ```powershell
  uv run python -m mini_cochise.cli eval --config configs/eval.yaml --limit 5 --pilot --mock
  ```

  Mock results validate wiring only; they are not an experimental comparison.
  The report records `mode: mock`.

## Output schema

Both `results.csv` and `pilot_results.csv` use:

`run_id,task_id,system,success,steps,tool_calls,prompt_tokens,completion_tokens,duration_s,cost,stop_reason,failure_type`

Rows are derived from each run's JSONL via `analysis.collect_run_metrics`, so
the CSV and `analyze` use the same metric definitions. The CSV is rewritten
after every run so completed first-round results survive an interrupted later
round.

## Reset and freeze

- Live evaluation defaults to `reset_each_run: true`: B1/B2 runs reset the
  shared VM lab through `VmLabEnvironment.reset()` before execution. B0 does
  not touch the target and skips reset. Use `--no-reset` only with a documented
  reason.
- The runner hashes `tasks/manifest.json` plus every referenced verifier file
  before and after the evaluation. A change raises `EvaluationError`.
- For B2-inclusive live runs, the CLI requires `PLANNER_MODEL`,
  `EXECUTOR_MODEL` and `COMPRESSOR_MODEL` to name the same model so the
  B1/B2 comparison changes architecture only. `--allow-model-differences`
  overrides this for a deliberately controlled model experiment.
- Evaluation is CLI-only and does not depend on the `serve` frontend command.

## Files

- `src/mini_cochise/evaluation.py`: baseline runners, config, evaluation loop,
  CSV/metadata/report output.
- `src/mini_cochise/prompts/baseline_single.md`: B0 prompt.
- `src/mini_cochise/prompts/baseline_react.md`: B1 prompt.
- `configs/eval.yaml`: formal and pilot defaults.
- `tests/test_s9_evaluation.py`: B0/B1/eval runner/CLI coverage.

## Completed run (2026-12-19)

- Live pilot: 15 runs over `P01, P04, P07, P10, P11`, one repeat per system.
- Formal: 60 runs over P01–P12, B0 ×1, B1 ×2, B2 ×2, with reset before every
  B1/B2 run.
- Results: B0 1/12, B1 11/24, B2 8/24; B2 did not beat B1. The negative result
  and trace-level causes are recorded in `eval/failure_analysis.md`; the frozen
  tasks and verifiers were not changed.
