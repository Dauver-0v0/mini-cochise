"""Replay and aggregate analysis for JSONL run logs (S7)."""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from pydantic import Field

from .models import StrictModel

FAILURE_TYPES = (
    "format_error",
    "tool_error",
    "timeout",
    "planning_loop",
    "budget_exhausted",
    "wrong_hypothesis",
    "unknown",
)

CSV_COLUMNS = (
    "run_id",
    "task_id",
    "system",
    "success",
    "steps",
    "tool_calls",
    "prompt_tokens",
    "completion_tokens",
    "duration_s",
    "cost",
    "stop_reason",
    "failure_type",
)

_HUMAN_EVENTS = {
    "human_intervention",
    "manual_intervention",
    "human_help",
    "human_takeover",
}


class AnalysisError(RuntimeError):
    """Raised when a replay/analyze input cannot be read."""


class RunMetrics(StrictModel):
    run_id: str
    task_id: str
    system: str = "mini-cochise"
    success: bool = False
    steps: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    duration_s: float = Field(default=0.0, ge=0)
    cost: float = Field(default=0.0, ge=0)
    stop_reason: str = "unknown"
    failure_type: str = ""


class AnalysisSummary(StrictModel):
    runs: int = 0
    success_count: int = 0
    success_rate: float = 0.0
    avg_steps: float = 0.0
    avg_tool_calls: float = 0.0
    avg_tokens: float = 0.0
    avg_duration: float = 0.0
    estimated_cost: float = 0.0
    avg_cost: float = 0.0
    human_interventions: int = 0
    human_intervention_rate: float = 0.0
    failure_types: dict[str, int] = Field(default_factory=dict)
    csv_path: str | None = None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise AnalysisError(f"log file is not readable: {path}") from exc
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AnalysisError(
                f"invalid JSON in {path}:{line_number}: {exc.msg}"
            ) from exc
        if isinstance(payload, dict):
            events.append(payload)
    return events


def _collect_files(inputs: Sequence[Path | str]) -> list[Path]:
    files: list[Path] = []
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            files.extend(sorted(path.rglob("*.jsonl")))
        elif path.is_file():
            files.append(path)
        else:
            raise AnalysisError(f"input path does not exist: {path}")
    return files


def _group_runs(files: Iterable[Path]) -> list[tuple[str, list[dict[str, Any]]]]:
    runs: list[tuple[str, list[dict[str, Any]]]] = []
    for file_path in files:
        events = _read_jsonl(file_path)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for event in events:
            run_id = event.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                continue
            grouped.setdefault(run_id, []).append(event)
        if not grouped:
            continue
        for run_id, run_events in grouped.items():
            runs.append((run_id, run_events))
    return runs


def _run_end_payload(events: list[dict[str, Any]]) -> dict[str, Any]:
    for event in reversed(events):
        if event.get("event") != "run_end":
            continue
        summary = event.get("result_summary")
        if isinstance(summary, dict):
            return summary
        if isinstance(summary, str):
            try:
                parsed = json.loads(summary)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
            return {"stop_reason": summary}
    return {}


def _parse_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _has_verifier_accepted(events: list[dict[str, Any]]) -> bool:
    return any(
        event.get("event") == "verifier"
        and str(event.get("result_summary", "")).startswith("accepted")
        for event in events
    )


def _classify_failure(
    events: list[dict[str, Any]], success: bool, stop_reason: str
) -> str:
    if success:
        return ""
    reason = (stop_reason or "unknown").strip().lower()
    direct = {
        "format_error": "format_error",
        "tool_error": "tool_error",
        "timeout": "timeout",
        "planning_loop": "planning_loop",
        "budget_exhausted": "budget_exhausted",
        "wrong_hypothesis": "wrong_hypothesis",
        "verifier_rejected": "wrong_hypothesis",
    }
    if reason in direct:
        return direct[reason]
    if reason == "no_progress":
        return "wrong_hypothesis"
    if reason in {"max_planner_rounds", "max_total_steps", "max_executor_steps"} or "budget" in reason:
        return "budget_exhausted"
    if "timeout" in reason:
        return "timeout"
    if "format" in reason or "json" in reason:
        return "format_error"

    summaries = [
        str(event.get("result_summary", ""))
        for event in events
        if event.get("result_summary")
    ]
    if any("timeout" in summary.lower() for summary in summaries):
        return "timeout"
    tool_errors = any(
        event.get("event") == "tool_result"
        and (
            str(event.get("result_summary", "")).lower().startswith("error")
            or "tool error" in str(event.get("result_summary", "")).lower()
        )
        for event in events
    )
    if tool_errors or reason in {"failed", "tool_failed"}:
        return "tool_error"
    if "planning" in reason or "loop" in reason:
        return "planning_loop"
    if "hypothesis" in reason:
        return "wrong_hypothesis"
    return "unknown"


def _run_metrics(run_id: str, events: list[dict[str, Any]]) -> RunMetrics:
    ordered = sorted(
        enumerate(events),
        key=lambda pair: (_parse_ts(pair[1].get("ts")) or float("inf"), pair[0]),
    )
    events = [event for _, event in ordered]
    end = _run_end_payload(events)
    success = bool(end.get("success", False))
    if "success" not in end:
        success = _has_verifier_accepted(events)
    stop_reason = str(end.get("stop_reason", "unknown") or "unknown")

    task_id = ""
    for event in events:
        value = event.get("task_id")
        if isinstance(value, str) and value:
            task_id = value
            break

    system = "mini-cochise"
    for event in events:
        if isinstance(event.get("system"), str) and event["system"]:
            system = event["system"]
            break
    if system == "mini-cochise":
        run_start = next(
            (event for event in events if event.get("event") == "run_start"), None
        )
        start_summary = (
            str(run_start.get("result_summary", "")) if run_start is not None else ""
        )
        system_match = re.search(r"system=([^\s,]+)", start_summary)
        mode_match = re.search(r"mode=(mock|live)", start_summary)
        if system_match:
            system = system_match.group(1)
        elif mode_match:
            system = f"mini-cochise-{mode_match.group(1)}"

    tool_calls = sum(1 for event in events if event.get("event") == "tool_call")
    steps = int(end.get("steps_used", tool_calls) or 0)
    prompt_tokens = sum(
        int(event.get("prompt_tokens") or 0)
        for event in events
        if isinstance(event.get("prompt_tokens"), (int, float))
    )
    completion_tokens = sum(
        int(event.get("completion_tokens") or 0)
        for event in events
        if isinstance(event.get("completion_tokens"), (int, float))
    )
    if prompt_tokens == 0 and end.get("prompt_tokens") is not None:
        prompt_tokens = int(end.get("prompt_tokens") or 0)
    if completion_tokens == 0 and end.get("completion_tokens") is not None:
        completion_tokens = int(end.get("completion_tokens") or 0)
    cost = sum(
        float(event.get("cost") or 0.0)
        for event in events
        if isinstance(event.get("cost"), (int, float))
    )
    if cost == 0 and end.get("cost") is not None:
        cost = max(0.0, float(end.get("cost") or 0.0))

    if end.get("duration_s") is not None:
        duration_s = max(0.0, float(end.get("duration_s") or 0.0))
    else:
        run_end_events = [e for e in events if e.get("event") == "run_end"]
        if run_end_events and run_end_events[-1].get("duration_ms") is not None:
            duration_s = max(0.0, float(run_end_events[-1]["duration_ms"]) / 1000.0)
        else:
            stamps = [ts for ts in (_parse_ts(e.get("ts")) for e in events) if ts is not None]
            duration_s = max(0.0, max(stamps) - min(stamps)) if len(stamps) >= 2 else 0.0

    failure_type = _classify_failure(events, success, stop_reason)
    return RunMetrics(
        run_id=run_id,
        task_id=task_id,
        system=system,
        success=success,
        steps=steps,
        tool_calls=tool_calls,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        duration_s=round(duration_s, 3),
        cost=round(cost, 8),
        stop_reason=stop_reason,
        failure_type=failure_type,
    )


def collect_run_metrics(
    inputs: Sequence[Path | str],
) -> tuple[list[RunMetrics], dict[str, int]]:
    files = _collect_files(inputs)
    runs = _group_runs(files)
    metrics: list[RunMetrics] = []
    human_interventions = 0
    human_runs = 0
    for run_id, events in runs:
        metrics.append(_run_metrics(run_id, events))
        run_intervened = False
        for event in events:
            name = str(event.get("event", "")).lower()
            if name in _HUMAN_EVENTS or event.get("agent") == "human" or name.startswith("human_"):
                human_interventions += 1
                run_intervened = True
        if run_intervened:
            human_runs += 1
    return metrics, {
        "human_interventions": human_interventions,
        "runs_with_human": human_runs,
    }


def summarize_metrics(rows: list[RunMetrics]) -> AnalysisSummary:
    run_count = len(rows)
    failure_types = {name: 0 for name in FAILURE_TYPES}
    for row in rows:
        if row.failure_type in failure_types:
            failure_types[row.failure_type] += 1
    if run_count == 0:
        return AnalysisSummary(failure_types=failure_types)
    total_tokens = sum(row.prompt_tokens + row.completion_tokens for row in rows)
    total_cost = sum(row.cost for row in rows)
    return AnalysisSummary(
        runs=run_count,
        success_count=sum(1 for row in rows if row.success),
        success_rate=round(sum(1 for row in rows if row.success) / run_count, 4),
        avg_steps=round(sum(row.steps for row in rows) / run_count, 3),
        avg_tool_calls=round(sum(row.tool_calls for row in rows) / run_count, 3),
        avg_tokens=round(total_tokens / run_count, 2),
        avg_duration=round(sum(row.duration_s for row in rows) / run_count, 3),
        estimated_cost=round(total_cost, 8),
        avg_cost=round(total_cost / run_count, 8),
        failure_types=failure_types,
    )


def write_csv(rows: Sequence[RunMetrics], path: Path | str) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            payload = row.model_dump()
            payload["success"] = "true" if row.success else "false"
            writer.writerow({column: payload[column] for column in CSV_COLUMNS})
    return output


def analyze_paths(
    inputs: Sequence[Path | str],
    *,
    out_csv: Path | str | None = None,
) -> AnalysisSummary:
    rows, extras = collect_run_metrics(inputs)
    summary = summarize_metrics(rows)
    summary.human_interventions = int(extras["human_interventions"])
    if summary.runs:
        summary.human_intervention_rate = round(
            int(extras["runs_with_human"]) / summary.runs, 4
        )
    if out_csv is not None:
        output = write_csv(rows, out_csv)
        summary.csv_path = str(output)
    return summary


def replay_file(path: Path | str) -> str:
    events = _read_jsonl(Path(path))
    ordered = sorted(
        enumerate(events),
        key=lambda pair: (_parse_ts(pair[1].get("ts")) or float("inf"), pair[0]),
    )
    lines: list[str] = []
    for _, event in ordered:
        kind = event.get("event")
        if not isinstance(kind, str):
            continue
        if kind not in {
            "run_start",
            "planner",
            "task_start",
            "tool_call",
            "tool_result",
            "kb_update",
            "context_compaction",
            "verifier",
            "task_end",
            "run_end",
            "llm_call",
        }:
            continue
        event_id = event.get("id") or "-"
        ts = event.get("ts") or "-"
        parts = [f"[{event_id}] {ts} {kind}"]
        if event.get("agent"):
            parts.append(f"agent={event['agent']}")
        if event.get("tool"):
            parts.append(f"tool={event['tool']}")
        if event.get("model"):
            parts.append(f"model={event['model']}")
        if event.get("prompt_tokens") is not None or event.get("completion_tokens") is not None:
            parts.append(
                f"tokens={event.get('prompt_tokens') or 0}+{event.get('completion_tokens') or 0}"
            )
        if event.get("before_tokens") is not None or event.get("after_tokens") is not None:
            parts.append(
                f"context_tokens={event.get('before_tokens')}->{event.get('after_tokens')}"
            )
        summary = event.get("result_summary") or event.get("args_summary")
        if summary:
            text = str(summary).replace("\n", " ")
            parts.append(text[:400])
        lines.append(" | ".join(parts))

    end = _run_end_payload(events)
    stop_reason = str(end.get("stop_reason", "unknown") or "unknown")
    if end.get("success") is not None:
        lines.append(f"stop_reason: {stop_reason} | success={bool(end.get('success'))}")
    else:
        accepted = _has_verifier_accepted(events)
        lines.append(f"stop_reason: {stop_reason} | verifier_accepted={accepted}")
    return "\n".join(lines)
