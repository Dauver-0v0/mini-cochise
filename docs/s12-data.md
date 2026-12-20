# S12 Real Data for the Six Entries

## API

- `GET /api/tools` — built-in ToolRegistry records with enabled, timeout and
  runtime health check.
- `GET /api/assets` — assets derived from task scopes, `lab/target.compose.yml`,
  audit API source and matching log event IDs.
- `GET /api/records` — in-memory sessions plus on-disk JSONL traces;
  `GET /api/records/export` returns the same dataset as a JSON attachment.
- `GET /api/failures` — scan formal/pilot/session JSONL logs with
  `collect_run_metrics`; each record includes failure type, reason, retry
  suggestion and replay URL.
- `GET /api/replay/{run_id}` — text replay of the corresponding JSONL trace.
- `GET /api/knowledge?q=...` — aggregate facts from `logs/**/kb.json`;
  source, evidence event, tags and confidence are preserved. Secret-like token
  values are redacted.
- `GET /api/settings` / `PUT /api/settings` — models from environment, budgets
  from `configs/eval.yaml`, API key configured flag, and persisted
  `cache_enabled` / `theme` preferences in `logs/ui_settings.json`.

## Traceability

- Tools: `src/mini_cochise/tools/registry.py`.
- Assets: task manifest scopes, compose seed, audit API source, and
  `logs/**/*.jsonl` event references.
- Records: each row carries its `jsonl_path`; disk JSONL count is covered by
  tests.
- Failures: generated from JSONL via `analysis.collect_run_metrics`; replay
  links point to the same trace.
- Knowledge: each note carries `source` (`kb.json#F#`) and `evidence_event`.
- Settings: UI preferences persist to `logs/ui_settings.json`; API Key value is
  never returned.

Data extraction into a formal AssetRegistry / GitHub tool onboarding belongs
to S12A.
