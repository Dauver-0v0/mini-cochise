import csv
import json
from pathlib import Path

import pytest

from mini_cochise.analysis import (
    CSV_COLUMNS,
    FAILURE_TYPES,
    analyze_paths,
    replay_file,
)
from mini_cochise.cli import main


def _event(run_id, task_id, event, ts, **fields):
    payload = {
        "ts": ts,
        "run_id": run_id,
        "task_id": task_id,
        "event": event,
    }
    payload.update(fields)
    return payload


def _sample_events() -> list[dict]:
    events: list[dict] = []

    # Successful run with one human intervention, system field B2.
    def t(second):
        return f"2026-12-19T10:00:{second:02d}Z"

    events += [
        _event("run-ok", "T00", "run_start", t(0), task_id_context="T00", system="B2",
               result_summary="task=T00 mode=live"),
        _event("run-ok", "T00", "planner", t(1), agent="planner",
               prompt_tokens=100, completion_tokens=20, cost=0.001,
               result_summary='{"goal": "recover proof"}'),
        _event("run-ok", "T00", "task_start", t(2), agent="controller",
               result_summary="round=1"),
        _event("run-ok", "T00", "tool_call", t(3), agent="executor",
               tool="read_file", args_summary='{"path": "encoded.txt"}'),
        _event("run-ok", "T00", "tool_result", t(4), agent="executor",
               tool="read_file", result_summary='{"ok": true}'),
        _event("run-ok", "T00", "kb_update", t(5), agent="executor",
               result_summary="attempt=A1"),
        _event("run-ok", "T00", "tool_call", t(6), agent="executor",
               tool="submit_proof", args_summary='{"proof": "<redacted>"}'),
        _event("run-ok", "T00", "tool_result", t(7), agent="executor",
               tool="submit_proof", result_summary='{"status": "accepted"}'),
        _event("run-ok", "T00", "verifier", t(8), agent="controller",
               result_summary="accepted: sha256 match"),
        _event("run-ok", "T00", "task_end", t(9), agent="controller",
               result_summary="status=done"),
        _event("run-ok", "T00", "human_intervention", "2026-12-19T10:00:09.500Z",
               agent="human", result_summary="manual reset"),
        _event("run-ok", "T00", "run_end", t(10),
               result_summary=json.dumps({
                   "success": True,
                   "stop_reason": "verifier_accepted",
                   "steps_used": 2,
                   "duration_s": 10.0,
               })),
    ]

    # format_error
    events += [
        _event("run-format", "T01", "run_start", "2026-12-19T10:01:00Z",
               result_summary="task=T01 mode=live"),
        _event("run-format", "T01", "planner", "2026-12-19T10:01:01Z",
               prompt_tokens=50, completion_tokens=5, cost=0.0005,
               result_summary="format_error: bad json"),
        _event("run-format", "T01", "run_end", "2026-12-19T10:01:03Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "format_error",
                   "steps_used": 0, "duration_s": 3.0,
               })),
    ]

    # tool_error
    events += [
        _event("run-tool", "T02", "run_start", "2026-12-19T10:02:00Z",
               result_summary="task=T02 mode=mock"),
        _event("run-tool", "T02", "planner", "2026-12-19T10:02:01Z",
               prompt_tokens=10, completion_tokens=0, cost=0.00025),
        _event("run-tool", "T02", "tool_call", "2026-12-19T10:02:02Z",
               tool="run_shell", args_summary='{"command": "false"}'),
        _event("run-tool", "T02", "tool_result", "2026-12-19T10:02:02Z",
               tool="run_shell", result_summary="error: exit code 1"),
        _event("run-tool", "T02", "run_end", "2026-12-19T10:02:04Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "tool_error",
                   "steps_used": 1, "duration_s": 4.0,
               })),
    ]

    # timeout
    events += [
        _event("run-timeout", "T00", "run_start", "2026-12-19T10:03:00Z",
               result_summary="task=T00 mode=live"),
        _event("run-timeout", "T00", "planner", "2026-12-19T10:03:01Z",
               prompt_tokens=20, completion_tokens=10),
        _event("run-timeout", "T00", "tool_call", "2026-12-19T10:03:02Z",
               tool="run_shell", args_summary='{"command": "sleep 100"}'),
        _event("run-timeout", "T00", "tool_result", "2026-12-19T10:03:03Z",
               tool="run_shell", result_summary="error: timeout after 5s"),
        _event("run-timeout", "T00", "run_end", "2026-12-19T10:03:05Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "timeout",
                   "steps_used": 1, "duration_s": 5.0,
               })),
    ]

    # planning_loop
    events += [
        _event("run-loop", "T00", "run_start", "2026-12-19T10:04:00Z",
               result_summary="task=T00 mode=live"),
        _event("run-loop", "T00", "planner", "2026-12-19T10:04:01Z",
               prompt_tokens=30, completion_tokens=10),
        _event("run-loop", "T00", "tool_call", "2026-12-19T10:04:02Z",
               tool="run_shell", args_summary='{"command": "ls"}'),
        _event("run-loop", "T00", "tool_result", "2026-12-19T10:04:02Z",
               tool="run_shell", result_summary='{"exit_code": 0}'),
        _event("run-loop", "T00", "tool_call", "2026-12-19T10:04:03Z",
               tool="run_shell", args_summary='{"command": "ls"}'),
        _event("run-loop", "T00", "tool_result", "2026-12-19T10:04:03Z",
               tool="run_shell", result_summary='{"exit_code": 0}'),
        _event("run-loop", "T00", "run_end", "2026-12-19T10:04:06Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "planning_loop",
                   "steps_used": 2, "duration_s": 6.0,
               })),
    ]

    # budget_exhausted
    events += [
        _event("run-budget", "T00", "run_start", "2026-12-19T10:05:00Z",
               result_summary="task=T00 mode=live"),
        _event("run-budget", "T00", "planner", "2026-12-19T10:05:01Z",
               prompt_tokens=40, completion_tokens=10),
        _event("run-budget", "T00", "run_end", "2026-12-19T10:05:07Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "budget_exhausted",
                   "steps_used": 2, "duration_s": 7.0,
               })),
    ]

    # wrong_hypothesis from no_progress, and unknown.
    events += [
        _event("run-wrong", "T00", "run_start", "2026-12-19T10:06:00Z",
               result_summary="task=T00 mode=live"),
        _event("run-wrong", "T00", "run_end", "2026-12-19T10:06:08Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "no_progress",
                   "steps_used": 2, "duration_s": 8.0,
               })),
        _event("run-unknown", "T00", "run_start", "2026-12-19T10:07:00Z",
               result_summary="task=T00 mode=live"),
        _event("run-unknown", "T00", "run_end", "2026-12-19T10:07:01Z",
               result_summary=json.dumps({
                   "success": False, "stop_reason": "unexpected_reason",
                   "steps_used": 0, "duration_s": 1.0,
               })),
    ]
    return events


def test_analyze_sample_jsonl_metrics_and_csv(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    sample = logs / "sample.jsonl"
    sample.write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in _sample_events()) + "\n",
        encoding="utf-8",
    )
    # Non-run JSONL (like llm/lab logs) should be ignored.
    (logs / "other.jsonl").write_text('{"role": "planner", "model": "x"}\n', encoding="utf-8")
    csv_path = tmp_path / "results.csv"

    summary = analyze_paths([logs], out_csv=csv_path)
    assert summary.runs == 8
    assert summary.success_count == 1
    assert summary.success_rate == 0.125
    assert summary.avg_steps == 1.25
    assert summary.avg_tool_calls == 0.75
    assert summary.avg_tokens == 38.12  # 305 / 8 = 38.125, Python round-half-even
    assert summary.avg_duration == 5.5
    assert summary.estimated_cost == pytest.approx(0.00175)
    assert summary.human_interventions == 1
    assert summary.human_intervention_rate == 0.125
    assert summary.failure_types == {name: 1 for name in FAILURE_TYPES}
    assert summary.csv_path == str(csv_path)

    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert tuple(rows[0].keys()) == CSV_COLUMNS
    assert len(rows) == 8
    by_id = {row["run_id"]: row for row in rows}
    assert by_id["run-ok"]["success"] == "true"
    assert by_id["run-ok"]["system"] == "B2"
    assert by_id["run-ok"]["failure_type"] == ""
    assert by_id["run-ok"]["steps"] == "2"
    assert by_id["run-ok"]["tool_calls"] == "2"
    assert by_id["run-format"]["failure_type"] == "format_error"
    assert by_id["run-tool"]["failure_type"] == "tool_error"
    assert by_id["run-timeout"]["failure_type"] == "timeout"
    assert by_id["run-loop"]["failure_type"] == "planning_loop"
    assert by_id["run-budget"]["failure_type"] == "budget_exhausted"
    assert by_id["run-wrong"]["failure_type"] == "wrong_hypothesis"
    assert by_id["run-unknown"]["failure_type"] == "unknown"


def test_replay_is_chronological_and_does_not_call_llm(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("replay must not call an LLM")

    monkeypatch.setattr("litellm.completion", forbidden)
    events = [
        event for event in _sample_events() if event["run_id"] == "run-ok"
    ]
    replay_path = tmp_path / "replay.jsonl"
    # Deliberately write events out of chronological order.
    replay_path.write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in reversed(events)) + "\n",
        encoding="utf-8",
    )
    text = replay_file(replay_path)
    order = [
        text.index("run_start"),
        text.index("planner"),
        text.index("task_start"),
        text.index("tool_call"),
        text.index("tool_result"),
        text.index("kb_update"),
        text.index("verifier"),
        text.index("task_end"),
        text.index("run_end"),
    ]
    assert order == sorted(order)
    assert "stop_reason: verifier_accepted | success=True" in text
    assert "tool=submit_proof" in text
    assert "accepted: sha256 match" in text

    code = main(["replay", str(replay_path)])
    assert code == 0
    assert "stop_reason: verifier_accepted" in capsys.readouterr().out


def test_analyze_cli_writes_csv(tmp_path, capsys):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "sample.jsonl").write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in _sample_events()) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "smoke_results.csv"
    assert main(["analyze", str(logs), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "runs: 8" in printed
    assert "success_rate: 0.1250" in printed
    assert "failure_types:" in printed
    assert "csv:" in printed
    assert out.is_file()
    header = out.read_text(encoding="utf-8").splitlines()[0]
    assert header == ",".join(CSV_COLUMNS)
