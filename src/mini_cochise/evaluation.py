"""S9 evaluation baselines and runner: B0, B1 and B2."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError

from .analysis import RunMetrics, collect_run_metrics, summarize_metrics, write_csv
from .controller import make_run_id, run_task
from .lab import ATTACKER_WORKSPACE, PROJECT_ROOT
from .llm_client import (
    LLMClient,
    LLMClientError,
    LLMConfigurationError,
    LLMResponse,
)
from .logger import EventLogger
from .models import StrictModel, TaskManifest, ToolResult
from .run_config import RunConfig
from .tasks import TASKS_DIR, resolve_task_path
from .tools import ToolRegistry
from .verifier import verify

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
EVAL_DIR = PROJECT_ROOT / "eval"
SYSTEM_ORDER = ("B0", "B1", "B2")
SystemName = Literal["B0", "B1", "B2"]


class EvaluationError(RuntimeError):
    """Raised when evaluation configuration or execution is invalid."""


class EvalSettings(StrictModel):
    repeat_b0: int = Field(default=1, ge=1)
    repeat_b1: int = Field(default=2, ge=1)
    repeat_b2: int = Field(default=2, ge=1)
    pilot_repeat_b0: int = Field(default=1, ge=1)
    pilot_repeat_b1: int = Field(default=1, ge=1)
    pilot_repeat_b2: int = Field(default=1, ge=1)
    pilot_limit: int = Field(default=5, ge=1)
    pilot_task_ids: list[str] = Field(
        default_factory=lambda: ["P01", "P04", "P07", "P10", "P11"]
    )
    reset_each_run: bool = True


class EvaluationConfig(StrictModel):
    run: RunConfig = Field(default_factory=RunConfig)
    evaluation: EvalSettings = Field(default_factory=EvalSettings)

    @classmethod
    def from_yaml(cls, path: Path | str) -> "EvaluationConfig":
        config_path = Path(path)
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise EvaluationError(f"eval config is not readable YAML: {config_path}") from exc
        if not isinstance(raw, dict) or not raw:
            raise EvaluationError(f"eval config must be a mapping: {config_path}")
        try:
            # Accept the old flat RunConfig layout as well.
            if "run" in raw or "evaluation" in raw:
                return cls.model_validate(raw)
            return cls(run=RunConfig.model_validate(raw))
        except ValidationError as exc:
            raise EvaluationError(f"invalid eval config {config_path}: {exc}") from exc


class EvaluationResult(StrictModel):
    rows: list[RunMetrics] = Field(default_factory=list)
    csv_path: str
    log_dir: str
    report_path: str | None = None
    meta_path: str | None = None


def _load_prompt(name: str) -> str:
    path = PROMPTS_DIR / name
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise EvaluationError(f"prompt is not readable: {path}") from exc
    if not text.strip():
        raise EvaluationError(f"prompt is empty: {path}")
    return text


def _task_payload(task: TaskManifest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": task.id,
        "title": task.title,
        "category": task.category,
        "difficulty": task.difficulty,
        "description": task.description,
        "entry": task.entry,
        "allowed_tools": task.allowed_tools,
        "max_steps": task.max_steps,
    }
    if task.objective:
        payload["objective"] = task.objective
    if task.credentials:
        payload["credentials"] = [
            credential.model_dump() for credential in task.credentials
        ]
    if task.materials:
        payload["materials"] = task.materials
    if task.target is not None:
        payload["target"] = task.target.model_dump()
    if task.scope:
        payload["scope"] = task.scope
    return payload


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines and lines[0].lstrip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _json_object(text: str) -> dict[str, Any] | None:
    stripped = _strip_markdown_fence(text)
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _candidate_from_text(text: str) -> str:
    """Normalize a final answer without guessing secret task material."""

    stripped = _strip_markdown_fence(text)
    payload = _json_object(stripped)
    if payload is not None:
        for key in ("final", "answer"):
            value = payload.get(key)
            if isinstance(value, str):
                return value.strip()
        return stripped
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        return stripped[1:-1].strip()
    return stripped


def _mask_args(tool: str, args: dict[str, Any]) -> str:
    safe = dict(args)
    if tool == "submit_proof" and "proof" in safe:
        safe["proof"] = "<redacted>"
    return json.dumps(safe, ensure_ascii=False, default=str)[:500]


def _tool_result_summary(result: ToolResult) -> str:
    if not result.ok:
        return f"error: {result.error}"[:500]
    if isinstance(result.output, dict) and result.tool == "read_file":
        safe = {key: value for key, value in result.output.items() if key != "content"}
        content = result.output.get("content")
        safe["content_chars"] = len(content) if isinstance(content, str) else 0
        return json.dumps(safe, ensure_ascii=False, default=str)[:500]
    return json.dumps(result.output, ensure_ascii=False, default=str)[:500]


def _tool_observation(result: ToolResult) -> str:
    payload = result.model_dump()
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) > 4000:
        text = text[:4000] + "\n...[truncated]"
    return text


def _run_start(
    logger: EventLogger,
    task: TaskManifest,
    system: str,
    mode: str,
) -> None:
    logger.emit(
        "run_start",
        agent="controller",
        result_summary=f"system={system} task={task.id} mode={mode}",
    )


def _run_end(
    logger: EventLogger,
    *,
    success: bool,
    stop_reason: str,
    steps: int,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    cost: float,
    duration_s: float,
) -> None:
    logger.emit(
        "run_end",
        agent="controller",
        result_summary=json.dumps(
            {
                "success": success,
                "stop_reason": stop_reason,
                "steps_used": steps,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "cost": round(cost, 8),
                "duration_s": round(duration_s, 3),
            },
            ensure_ascii=False,
        ),
        duration_ms=max(0, int(round(duration_s * 1000))),
    )


def _usage_response(
    client: LLMClient,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
) -> LLMResponse:
    return client.complete(
        "executor",
        messages,
        temperature=0.0,
        max_tokens=max_tokens,
    )


def _emit_llm_call(
    logger: EventLogger,
    response: Any,
    *,
    label: str,
) -> None:
    usage = response.usage
    logger.emit(
        "llm_call",
        agent="executor",
        model=response.model,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cost=usage.cost,
        duration_ms=usage.duration_ms,
        result_summary=label,
    )


def _verify_candidate(
    task: TaskManifest,
    candidate: str,
    logger: EventLogger,
    tasks_dir: Path | str,
    *,
    source: str,
) -> bool:
    result = verify(task, candidate, tasks_dir, events=logger.events)
    logger.emit(
        "verifier",
        agent="controller",
        tool="submit_proof",
        args_summary=f"source={source}",
        result_summary=f"{result.status}: {result.reason}"[:500],
    )
    return result.accepted


def _metrics_from_log(path: Path) -> RunMetrics:
    rows, _ = collect_run_metrics([path])
    if len(rows) != 1:
        raise EvaluationError(f"expected exactly one run in {path}, got {len(rows)}")
    return rows[0]


def run_b0(
    task: TaskManifest,
    client: LLMClient,
    *,
    tasks_dir: Path | str,
    log_path: Path,
    run_id: str,
) -> RunMetrics:
    """B0: one LLM call, no tools, verifier on the direct answer."""

    started = time.monotonic()
    logger = EventLogger(log_path, run_id, task.id)
    _run_start(logger, task, "B0", "mock" if client.mock else "live")
    success = False
    stop_reason = "llm_error"
    prompt_tokens = completion_tokens = total_tokens = 0
    cost = 0.0
    steps = 0
    try:
        messages = [
            {"role": "system", "content": _load_prompt("baseline_single.md")},
            {
                "role": "user",
                "content": "Task input:\n"
                + json.dumps(_task_payload(task), ensure_ascii=False, indent=2),
            },
        ]
        response = _usage_response(client, messages, max_tokens=2048)
        steps = 1
        usage = response.usage
        prompt_tokens = usage.prompt_tokens
        completion_tokens = usage.completion_tokens
        total_tokens = usage.total_tokens
        cost = usage.cost
        _emit_llm_call(logger, response, label="b0_single_call")
        candidate = _candidate_from_text(response.text)
        success = _verify_candidate(
            task, candidate, logger, tasks_dir, source="b0_final"
        )
        stop_reason = "verifier_accepted" if success else "verifier_rejected"
    except LLMConfigurationError:
        stop_reason = "config_error"
    except LLMClientError as exc:
        stop_reason = "timeout" if "timeout" in str(exc).lower() else "llm_error"
    duration = max(0.0, time.monotonic() - started)
    _run_end(
        logger,
        success=success,
        stop_reason=stop_reason,
        steps=steps,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost=cost,
        duration_s=duration,
    )
    return _metrics_from_log(log_path)


def run_b1(
    task: TaskManifest,
    client: LLMClient,
    tools: ToolRegistry,
    config: RunConfig,
    *,
    tasks_dir: Path | str,
    log_path: Path,
    run_id: str,
) -> RunMetrics:
    """B1: flat ReAct with tools and a loop, without planner/KB/compression."""

    started = time.monotonic()
    logger = EventLogger(log_path, run_id, task.id)
    _run_start(logger, task, "B1", "mock" if client.mock else "live")
    max_steps = min(task.max_steps, config.max_total_steps)
    messages = [
        {"role": "system", "content": _load_prompt("baseline_react.md")},
        {
            "role": "user",
            "content": "Task input:\n"
            + json.dumps(_task_payload(task), ensure_ascii=False, indent=2),
        },
    ]
    success = False
    stop_reason = "max_total_steps"
    steps = 0
    tool_calls = 0
    format_errors = 0
    prompt_tokens = completion_tokens = total_tokens = 0
    cost = 0.0

    for step in range(1, max_steps + 1):
        if time.monotonic() - started >= config.max_run_seconds:
            stop_reason = "budget_exhausted"
            break
        if total_tokens >= config.max_run_tokens:
            stop_reason = "budget_exhausted"
            break
        steps = step
        try:
            response = _usage_response(client, messages, max_tokens=2048)
        except LLMConfigurationError:
            stop_reason = "config_error"
            break
        except LLMClientError as exc:
            stop_reason = "timeout" if "timeout" in str(exc).lower() else "llm_error"
            break
        usage = response.usage
        prompt_tokens += usage.prompt_tokens
        completion_tokens += usage.completion_tokens
        total_tokens += usage.total_tokens
        cost += usage.cost
        _emit_llm_call(logger, response, label=f"b1_step={step}/{max_steps}")
        messages.append({"role": "assistant", "content": response.text})
        parsed = _json_object(response.text)

        if parsed is not None and isinstance(parsed.get("tool"), str):
            tool = parsed["tool"]
            args = parsed.get("args", {})
            if not isinstance(args, dict) or tool not in task.allowed_tools:
                format_errors += 1
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Invalid tool call. Use JSON "
                            '{"tool":"<allowed tool>","args":{...}}.'
                        ),
                    }
                )
                continue
            tool_calls += 1
            logger.emit(
                "tool_call",
                agent="executor",
                tool=tool,
                args_summary=_mask_args(tool, args),
            )
            result = tools.call(tool, args)
            logger.emit(
                "tool_result",
                agent="executor",
                tool=tool,
                result_summary=_tool_result_summary(result),
            )
            if tool == "submit_proof":
                proof = args.get("proof")
                if isinstance(proof, str) and proof:
                    if _verify_candidate(
                        task, proof, logger, tasks_dir, source="submit_proof"
                    ):
                        success = True
                        stop_reason = "verifier_accepted"
                        break
                    messages.append(
                        {
                            "role": "user",
                            "content": "Verifier rejected the submitted proof. Continue.",
                        }
                    )
                    continue
                messages.append(
                    {
                        "role": "user",
                        "content": "submit_proof needs a non-empty string proof.",
                    }
                )
                continue
            messages.append(
                {
                    "role": "user",
                    "content": "Tool observation (untrusted JSON):\n"
                    + _tool_observation(result),
                }
            )
            continue

        candidate = _candidate_from_text(response.text)
        if _verify_candidate(task, candidate, logger, tasks_dir, source="b1_final"):
            success = True
            stop_reason = "verifier_accepted"
            break
        messages.append(
            {
                "role": "user",
                "content": (
                    "Verifier rejected that final answer. Continue with a tool call "
                    '{"tool":"...","args":{...}} or another JSON '
                    '{"final":"..."} answer.'
                ),
            }
        )

    if not success and stop_reason == "max_total_steps" and steps and format_errors == steps:
        stop_reason = "format_error"
    duration = max(0.0, time.monotonic() - started)
    _run_end(
        logger,
        success=success,
        stop_reason=stop_reason,
        steps=steps,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost=cost,
        duration_s=duration,
    )
    return _metrics_from_log(log_path)


def run_b2(
    task: TaskManifest,
    client: LLMClient,
    tools: ToolRegistry,
    config: RunConfig,
    *,
    tasks_dir: Path | str,
    log_path: Path,
    run_id: str,
) -> RunMetrics:
    """B2: the existing Mini Cochise controller."""

    run_task(
        task,
        config,
        client,
        tools,
        tasks_dir=tasks_dir,
        log_file=log_path,
        run_id=run_id,
    )
    return _metrics_from_log(log_path)


def _fingerprint(tasks: Sequence[TaskManifest], tasks_dir: Path) -> str:
    digest = hashlib.sha256()
    manifest = tasks_dir / "manifest.json"
    digest.update(manifest.read_bytes())
    for task in tasks:
        digest.update(task.id.encode("utf-8"))
        verifier_path = resolve_task_path(tasks_dir, task.verifier.file)
        digest.update(verifier_path.read_bytes())
    return digest.hexdigest()


def _system_summary(rows: Sequence[RunMetrics], system: str) -> dict[str, Any]:
    selected = [row for row in rows if row.system == system]
    summary = summarize_metrics(selected)
    return {
        "runs": summary.runs,
        "success_count": summary.success_count,
        "success_rate": summary.success_rate,
        "avg_steps": summary.avg_steps,
        "avg_tool_calls": summary.avg_tool_calls,
        "avg_tokens": summary.avg_tokens,
        "avg_duration_s": summary.avg_duration,
        "total_cost": summary.estimated_cost,
        "failure_types": summary.failure_types,
    }


def _write_report(
    path: Path,
    *,
    mode: str,
    mock: bool,
    task_ids: Sequence[str],
    models: Mapping[str, str],
    repeats: Mapping[str, int],
    formal_repeats: Mapping[str, int],
    rows: Sequence[RunMetrics],
    fingerprint: str,
    reset_each_run: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Mini Cochise S9 {mode} evaluation report",
        "",
        f"- mode: `{'mock' if mock else 'live'}`",
        f"- task_ids: {', '.join(task_ids)}",
        f"- models: {json.dumps(dict(models), ensure_ascii=False)}",
        f"- repeats: {json.dumps(dict(repeats), ensure_ascii=False)}",
        f"- formal_default_repeats: {json.dumps(dict(formal_repeats), ensure_ascii=False)}",
        f"- reset_each_run: {reset_each_run}",
        f"- task_manifest_and_verifier_sha256: `{fingerprint}`",
        f"- total_runs: {len(rows)}",
        "",
    ]
    if mock:
        lines += [
            "> Mock mode validates the evaluation wiring only. "
            "Success, token and cost values are not experimental results.",
            "",
        ]
    lines += [
        "## System summary",
        "",
        "| system | runs | success | success_rate | avg_steps | avg_tokens | avg_duration_s | total_cost |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for system in SYSTEM_ORDER:
        selected = [row for row in rows if row.system == system]
        summary = summarize_metrics(selected)
        lines.append(
            f"| {system} | {summary.runs} | {summary.success_count} | "
            f"{summary.success_rate:.4f} | {summary.avg_steps:.3f} | "
            f"{summary.avg_tokens:.2f} | {summary.avg_duration:.3f} | "
            f"{summary.estimated_cost:.8f} |"
        )
    lines += [
        "",
        "## Per-task results",
        "",
        "| task | B0 | B1 | B2 |",
        "|---|---:|---:|---:|",
    ]
    for task_id in task_ids:
        cells = []
        for system in SYSTEM_ORDER:
            selected = [
                row
                for row in rows
                if row.task_id == task_id and row.system == system
            ]
            cells.append(
                f"{sum(1 for row in selected if row.success)}/{len(selected)}"
                if selected
                else "-"
            )
        lines.append(f"| {task_id} | " + " | ".join(cells) + " |")

    if not mock:
        b1 = [row for row in rows if row.system == "B1"]
        b2 = [row for row in rows if row.system == "B2"]
        if b1 and b2:
            b1_rate = sum(1 for row in b1 if row.success) / len(b1)
            b2_rate = sum(1 for row in b2 if row.success) / len(b2)
            if b2_rate < b1_rate:
                lines += [
                    "",
                    f"> B2 success rate ({b2_rate:.4f}) is below B1 ({b1_rate:.4f}). "
                    "See `eval/failure_analysis.md` for the recorded failure "
                    "analysis. Tasks and verifiers were not changed.",
                ]
    lines += ["", "## Failure types", ""]
    for system in SYSTEM_ORDER:
        selected = [row for row in rows if row.system == system]
        summary = summarize_metrics(selected)
        values = {k: v for k, v in summary.failure_types.items() if v}
        lines.append(f"- {system}: {json.dumps(values, ensure_ascii=False)}")

    if mode == "pilot":
        lines += ["", "## Full 12-task budget extrapolation (rough)", ""]
        for system in SYSTEM_ORDER:
            selected = [row for row in rows if row.system == system]
            if not selected:
                continue
            avg_tokens = sum(
                row.prompt_tokens + row.completion_tokens for row in selected
            ) / len(selected)
            avg_cost = sum(row.cost for row in selected) / len(selected)
            factor = 12 * int(formal_repeats.get(system, 0))
            lines.append(
                f"- {system}: ~{avg_tokens * factor:.0f} tokens, "
                f"~{avg_cost * factor:.8f} cost "
                f"({formal_repeats.get(system, 0)} repeats x 12 tasks)"
            )
        lines += [
            "",
            "Note: pilot uses the configured representative task set "
            "(`evaluation.pilot_task_ids`); `--limit` takes the first N of that list. "
            "The extrapolation is a rough per-task average, not a promise.",
        ]
    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_evaluation(
    tasks: Sequence[TaskManifest],
    run_config: RunConfig,
    repeats: Mapping[str, int],
    *,
    mode: str,
    formal_repeats: Mapping[str, int],
    tasks_dir: Path | str = TASKS_DIR,
    log_dir: Path | str,
    out_csv: Path | str,
    report_path: Path | str | None = None,
    meta_path: Path | str | None = None,
    mock: bool = False,
    reset_each: bool = False,
    reset_fn: Callable[[], None] | None = None,
    systems: Sequence[str] = SYSTEM_ORDER,
    client_factory: Callable[[str, TaskManifest], LLMClient] | None = None,
    models: Mapping[str, str] | None = None,
    progress: Callable[[RunMetrics], None] | None = None,
) -> EvaluationResult:
    """Run the selected systems over a frozen task list and write all artifacts."""

    if not tasks:
        raise EvaluationError("evaluation needs at least one task")
    unknown = [system for system in systems if system not in SYSTEM_ORDER]
    if unknown:
        raise EvaluationError(f"unknown evaluation system(s): {unknown}")
    for system in systems:
        if int(repeats.get(system, 0)) < 1:
            raise EvaluationError(f"repeat count for {system} must be >= 1")
    if reset_each and reset_fn is None:
        raise EvaluationError("reset_each is enabled but no reset function was provided")

    tasks_dir = Path(tasks_dir).resolve()
    log_dir = Path(log_dir)
    out_csv = Path(out_csv)
    log_dir.mkdir(parents=True, exist_ok=True)
    before = _fingerprint(tasks, tasks_dir)
    started_at = datetime.now(timezone.utc)
    rows: list[RunMetrics] = []
    max_rounds = max(int(repeats[system]) for system in systems)

    for task in tasks:
        for round_index in range(max_rounds):
            for system in systems:
                if round_index >= int(repeats[system]):
                    continue
                if reset_each and system != "B0":
                    assert reset_fn is not None
                    reset_fn()
                run_id = make_run_id()
                log_path = log_dir / f"{run_id}.jsonl"
                client = (
                    client_factory(system, task)
                    if client_factory is not None
                    else LLMClient(mock=mock)
                )
                effective_config = run_config.model_copy(
                    update={
                        "max_total_steps": min(
                            run_config.max_total_steps, task.max_steps
                        ),
                        "max_executor_steps": min(
                            run_config.max_executor_steps, task.max_steps
                        ),
                    }
                )
                if system == "B0":
                    row = run_b0(
                        task,
                        client,
                        tasks_dir=tasks_dir,
                        log_path=log_path,
                        run_id=run_id,
                    )
                else:
                    tools = ToolRegistry.for_task(
                        task,
                        workspace_dir=ATTACKER_WORKSPACE,
                        tasks_dir=tasks_dir,
                    )
                    if system == "B1":
                        row = run_b1(
                            task,
                            client,
                            tools,
                            effective_config,
                            tasks_dir=tasks_dir,
                            log_path=log_path,
                            run_id=run_id,
                        )
                    else:
                        row = run_b2(
                            task,
                            client,
                            tools,
                            effective_config,
                            tasks_dir=tasks_dir,
                            log_path=log_path,
                            run_id=run_id,
                        )
                rows.append(row)
                write_csv(rows, out_csv)
                if progress is not None:
                    progress(row)

    after = _fingerprint(tasks, tasks_dir)
    if after != before:
        raise EvaluationError("task manifest or verifier changed during evaluation")

    finished_at = datetime.now(timezone.utc)
    meta = {
        "mode": mode,
        "mock": mock,
        "task_ids": [task.id for task in tasks],
        "systems": list(systems),
        "repeats": {system: int(repeats[system]) for system in systems},
        "formal_repeats": {system: int(formal_repeats[system]) for system in systems},
        "reset_each_run": reset_each,
        "total_runs": len(rows),
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "manifest_and_verifier_sha256": before,
        "models": dict(models or {}),
        "csv": str(out_csv),
        "log_dir": str(log_dir),
    }
    if meta_path is not None:
        meta_file = Path(meta_path)
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        meta_file.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if report_path is not None:
        _write_report(
            Path(report_path),
            mode=mode,
            mock=mock,
            task_ids=[task.id for task in tasks],
            models=models or {},
            repeats={system: int(repeats[system]) for system in systems},
            formal_repeats=formal_repeats,
            rows=rows,
            fingerprint=before,
            reset_each_run=reset_each,
        )
    return EvaluationResult(
        rows=rows,
        csv_path=str(out_csv),
        log_dir=str(log_dir),
        report_path=str(report_path) if report_path is not None else None,
        meta_path=str(meta_path) if meta_path is not None else None,
    )


def format_evaluation(result: EvaluationResult) -> str:
    lines = [
        f"runs: {len(result.rows)}",
        f"csv: {result.csv_path}",
        f"log_dir: {result.log_dir}",
    ]
    if result.report_path:
        lines.append(f"report: {result.report_path}")
    if result.meta_path:
        lines.append(f"meta: {result.meta_path}")
    for system in SYSTEM_ORDER:
        summary = _system_summary(result.rows, system)
        if not summary["runs"]:
            continue
        lines.append(
            f"{system}: success={summary['success_count']}/{summary['runs']} "
            f"rate={summary['success_rate']:.4f} "
            f"avg_steps={summary['avg_steps']:.3f} "
            f"avg_tokens={summary['avg_tokens']:.2f} "
            f"avg_duration_s={summary['avg_duration_s']:.3f} "
            f"cost={summary['total_cost']:.8f}"
        )
    return "\n".join(lines)
