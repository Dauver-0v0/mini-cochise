"""Controller: Planner -> Executor -> KB -> Verifier loop with budgets and JSONL logs (S5)."""

from __future__ import annotations

import hashlib
import inspect
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Event as ThreadEvent
from typing import Any, Callable

from pydantic import Field

from .budget import RunBudget
from .compressor import Compressor, CompressorOutput, estimate_tokens
from .executor import Executor
from .kb import KnowledgeBase
from .llm_client import LLMClient, LLMConfigurationError
from .logger import EventLogger
from .models import Event, StrictModel, TaskManifest, ToolResult
from .planner import Planner, PlannerBudget, PlannerResult
from .run_config import RunConfig
from .skills_store import normalize_skill_context
from . import storage_paths
from .storage import redact_text, redact_value
from .tasks import TASKS_DIR, ManifestError
from .team import TeamOutcome, run_team_consultation
from .tools import ToolRegistry
from .verifier import verify

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPEAT_CALL_LIMIT = 3
NO_PROGRESS_LIMIT = 3
CUSTOM_TASK_CATEGORY = "custom-red-team"


class ControllerError(RuntimeError):
    """Raised when the controller cannot be constructed."""


class RunReport(StrictModel):
    run_id: str
    task_id: str
    success: bool
    stop_reason: str
    planner_rounds: int = Field(default=0, ge=0)
    steps_used: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cost: float = Field(default=0.0, ge=0)
    duration_s: float = Field(default=0.0, ge=0)
    log_file: str
    run_dir: str | None = None
    summary: str = ""


def make_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"run-{stamp}-{uuid.uuid4().hex[:6]}"


def _role_model(client: LLMClient, role: str) -> str | None:
    if client.mock:
        return f"mock/{role}"
    try:
        return client.config.model_for(role)  # type: ignore[arg-type]
    except LLMConfigurationError:
        return None


def _planner_summary(result: PlannerResult) -> str:
    if result.status == "ok" and result.task_spec is not None:
        spec = result.task_spec
        return json.dumps(
            {
                "goal": spec.goal,
                "allowed_tools": spec.allowed_tools,
                "max_executor_steps": spec.max_executor_steps,
            },
            ensure_ascii=False,
        )[:500]
    return f"{result.status}: {result.error or ''}"[:500]


class Controller:
    def __init__(
        self,
        *,
        task: TaskManifest,
        config: RunConfig,
        client: LLMClient,
        tools: ToolRegistry,
        logger: EventLogger,
        kb: KnowledgeBase,
        budget: RunBudget | None = None,
        planner: Planner | None = None,
        executor: Executor | None = None,
        compressor: Compressor | None = None,
        run_dir: Path | str | None = None,
        tasks_dir: Path | str = TASKS_DIR,
        verifier_fn: Callable[..., object] = verify,
        stop_event: ThreadEvent | None = None,
        project_memory: list[dict[str, Any]] | None = None,
        confirmation_callback: Callable[[str, dict[str, Any], str], Any] | None = None,
        operator_message_source: Callable[[], list[dict[str, Any]]] | None = None,
        chat_history: list[dict[str, Any]] | None = None,
        recon_enabled: bool = False,
        team_enabled: bool = False,
        permission_mode: str = "sandbox",
        skills: list[dict[str, Any]] | None = None,
    ) -> None:
        self.task = task
        self.config = config
        self.client = client
        self.tools = tools
        self.logger = logger
        self.kb = kb
        self.skills = normalize_skill_context(skills)
        self.run_dir = Path(run_dir) if run_dir is not None else None
        self.tasks_dir = Path(tasks_dir)
        self.budget = budget or RunBudget(
            max_planner_rounds=config.max_planner_rounds,
            max_executor_steps=config.max_executor_steps,
            max_total_steps=config.max_total_steps,
            max_run_tokens=config.max_run_tokens,
            max_run_seconds=config.max_run_seconds,
        )
        self.planner = planner or Planner(client)
        self.executor = executor or Executor(
            client=client,
            tools=tools,
            task=task,
            kb=kb,
            logger=logger,
            budget=self.budget,
            stop_event=stop_event,
            confirmation_callback=confirmation_callback,
            skills=self.skills,
        )
        if self.skills:
            # Make sure an injected Executor also sees the selected skills.
            existing = getattr(self.executor, "skills", None)
            if existing is not None and not existing:
                try:
                    self.executor.skills = list(self.skills)
                except Exception:
                    pass
        self.compressor = compressor or Compressor(client)
        self.verifier_fn = verifier_fn
        self.stop_event = stop_event
        self.project_memory = list(project_memory or [])
        self.confirmation_callback = confirmation_callback
        self.operator_message_source = operator_message_source
        self.chat_history = list(chat_history or [])
        self.recon_enabled = recon_enabled
        self.team_enabled = bool(team_enabled)
        self.permission_mode = str(permission_mode or "sandbox")
        self.team_briefing: dict[str, Any] | None = None
        self._verified_candidates: set[str] = set()
        self._call_counts: dict[str, int] = {}
        self._attempt_cursor = 0
        self._last_progress = (0, 0)
        self._no_progress_rounds = 0
        self.compressed_context: CompressorOutput | None = None
        self._last_compaction_state: tuple[int, int, int, int] | None = None

    def _planner_context(self) -> dict[str, object]:
        if self.compressed_context is None:
            context: dict[str, object] = self.kb.planner_context(
                goal=self.task.description
            )
        else:
            compressed = self.compressed_context
            context = {
                "goal": self.task.description,
                "recent_summaries": [
                    summary.model_dump() for summary in self.kb.recent_summaries(3)
                ],
                "verified_facts": [fact.model_dump() for fact in compressed.facts],
                "failed_attempts": [
                    attempt.model_dump() for attempt in compressed.failed_attempts
                ],
                "next_hints": compressed.next_hints,
                "open_questions": compressed.open_questions,
                "candidate_proofs": [
                    {"status": candidate.status, "source": candidate.source}
                    for candidate in self.kb.candidate_proofs
                ],
                "counts": {
                    "facts": len(compressed.facts),
                    "attempts": len(self.kb.attempts),
                    "candidate_proofs": len(self.kb.candidate_proofs),
                    "summaries": len(self.kb.summaries),
                },
            }
        if self.project_memory:
            context["project_memory"] = self.project_memory[-15:]
        operator_messages = [
            fact.value
            for fact in self.kb.facts
            if fact.type == "operator_message"
        ][-10:]
        if operator_messages:
            context["operator_messages"] = operator_messages
        if self.chat_history:
            context["chat_history"] = self.chat_history[-10:]
        if self.team_briefing is not None:
            context["team_briefing"] = self.team_briefing
        if self.skills:
            context["skills"] = self.skills
        return context

    def _drain_operator_messages(self) -> None:
        if self.operator_message_source is None:
            return
        try:
            items = self.operator_message_source()
        except Exception:
            items = []
        for item in items or []:
            if isinstance(item, dict):
                content = str(item.get("content") or "").strip()
                event_id = str(item.get("event_id") or "") or "operator"
            else:
                content = str(item or "").strip()
                event_id = "operator"
            if not content:
                continue
            self.kb.add_fact(
                type="operator_message",
                value=content[:1000],
                evidence_event=event_id,
                confidence=1.0,
            )

    def _tool_available(self, tool: str) -> bool:
        if tool not in self.task.allowed_tools:
            return False
        available = getattr(self.tools, "available_tools", None)
        if available is None:
            return True
        try:
            return tool in available
        except TypeError:
            return False

    def _approve(self, tool: str, args: dict[str, Any], args_summary: str) -> tuple[bool, str]:
        callback = self.confirmation_callback
        if callback is None:
            return (True, "")
        try:
            decision = callback(tool, dict(args), args_summary)
        except Exception as exc:  # noqa: BLE001 - approval failures deny the call
            return (False, f"approval callback failed: {exc}")
        if isinstance(decision, tuple):
            allowed = bool(decision[0]) if decision else False
            reason = str(decision[1]) if len(decision) > 1 else ""
            return (allowed, reason)
        return (bool(decision), "")

    def _planner_task(self) -> TaskManifest:
        """Task view whose allowed_tools is the effective available set."""

        available = getattr(self.tools, "available_tools", None)
        if available is None:
            return self.task
        try:
            available_set = {str(name) for name in available}
        except TypeError:
            return self.task
        effective = [
            tool for tool in self.task.allowed_tools if tool in available_set
        ]
        if effective == list(self.task.allowed_tools):
            return self.task
        return self.task.model_copy(update={"allowed_tools": effective})

    def _allowed_external_capabilities(self) -> list[dict[str, Any]]:
        if not hasattr(self.tools, "external_capabilities"):
            return []
        try:
            capabilities = self.tools.external_capabilities()
        except Exception:
            return []
        allowed = set(self.task.allowed_tools)
        filtered: list[dict[str, Any]] = []
        for item in capabilities or []:
            if not isinstance(item, dict):
                continue
            names = {str(item.get("name") or ""), str(item.get("id") or "")}
            if names & allowed:
                filtered.append(item)
        return filtered

    def _run_recon(self) -> None:
        """Deterministic scoped HTTP probe before the first Planner round."""

        if not self.recon_enabled or self.task.target is None:
            return
        if not self._tool_available("http_request"):
            return
        url = self.task.entry or (self.task.target.base_url.rstrip("/") + "/")
        method = "HEAD"
        self.logger.emit(
            "recon_start",
            agent="system",
            tool="http_request",
            args_summary=json.dumps({"method": method, "url": url}, ensure_ascii=False),
            result_summary="deterministic recon before first planner round",
        )

        def request(verb: str) -> tuple[Any, str | None]:
            args = {"method": verb, "url": url}
            args_summary = json.dumps(args, ensure_ascii=False)
            approved, reason = self._approve("http_request", args, args_summary)
            if not approved:
                return (
                    ToolResult(
                        tool="http_request",
                        ok=False,
                        error=(
                            f"approval denied: {reason}"
                            if reason
                            else "approval denied by operator"
                        ),
                    ),
                    reason,
                )
            if hasattr(self.tools, "call"):
                return self.tools.call("http_request", args), None
            return self.tools.http_request(verb, url), None

        result = None
        try:
            result, _ = request("HEAD")
            status = (
                result.output.get("status_code")
                if result is not None
                and result.ok
                and isinstance(result.output, dict)
                else None
            )
            if result is not None and result.error and str(result.error).startswith(
                "approval denied"
            ):
                payload = {
                    "ok": False,
                    "method": method,
                    "url": url,
                    "error": redact_text(str(result.error))[:300],
                }
                result_event = self.logger.emit(
                    "recon_result",
                    agent="system",
                    tool="http_request",
                    args_summary=json.dumps(
                        {"method": method, "url": url}, ensure_ascii=False
                    ),
                    result_summary=json.dumps(payload, ensure_ascii=False)[:1000],
                )
                self.kb.add_fact(
                    type="recon_error",
                    value=payload,
                    evidence_event=result_event.id or "unknown",
                    confidence=0.3,
                )
                self._persist()
                return
            if result is None or not result.ok or status in (405, 501):
                method = "GET"
                alt, _ = request("GET")
                alt_denied = (
                    alt is not None
                    and alt.error is not None
                    and str(alt.error).startswith("approval denied")
                )
                if alt is not None and (
                    alt_denied or alt.ok or result is None or not result.ok
                ):
                    result = alt
        except Exception as exc:  # noqa: BLE001 - recon failure must not abort the run
            result = ToolResult(
                tool="http_request",
                ok=False,
                error=f"recon failed: {exc}",
            )
        if result is not None and result.ok and isinstance(result.output, dict):
            output = result.output
            headers = output.get("headers") if isinstance(output.get("headers"), dict) else {}
            interesting = {
                str(key).lower(): str(headers[key])
                for key in headers
                if str(key).lower()
                in {"server", "x-powered-by", "content-type", "location"}
            }
            payload: dict[str, Any] = {
                "ok": True,
                "method": method,
                "url": str(output.get("url") or url),
                "status_code": output.get("status_code"),
                "headers": interesting,
                "body_preview": str(output.get("body") or "")[:300],
            }
            payload = redact_value(payload)
            ok = True
        else:
            error = result.error if result is not None else "no recon result"
            payload = {
                "ok": False,
                "method": method,
                "url": url,
                "error": redact_text(str(error))[:300],
            }
            ok = False
        result_event = self.logger.emit(
            "recon_result",
            agent="system",
            tool="http_request",
            args_summary=json.dumps({"method": method, "url": url}, ensure_ascii=False),
            result_summary=json.dumps(payload, ensure_ascii=False)[:1000],
        )
        self.kb.add_fact(
            type="recon" if ok else "recon_error",
            value=payload,
            evidence_event=result_event.id or "unknown",
            confidence=0.85 if ok else 0.3,
        )
        self._persist()

    def _context_tokens(self) -> int:
        return estimate_tokens(
            json.dumps(self._planner_context(), ensure_ascii=False, default=str)
        )

    def _run_team(self) -> TeamOutcome:
        """Run the parallel expert consultation before the first Planner round."""

        context = self._planner_context()
        outcome = run_team_consultation(
            client=self.client,
            logger=self.logger,
            task=self.task,
            context=context,
            kb=self.kb,
        )
        self.budget.add_usage(outcome.usage)
        if outcome.briefing is not None:
            self.team_briefing = outcome.briefing
            self._persist()
        return outcome

    def _persist(self) -> None:
        if self.run_dir is None:
            return
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.kb.save(self.run_dir / "kb.json")
        if self.compressed_context is not None:
            (self.run_dir / "compression.json").write_text(
                self.compressed_context.model_dump_json(indent=2),
                encoding="utf-8",
            )

    def _maybe_compress(
        self, *, completed_rounds: int, force_interval: bool = False
    ) -> None:
        before_tokens = self._context_tokens()
        state = (
            len(self.kb.facts),
            len(self.kb.attempts),
            len(self.kb.summaries),
            len(self.kb.candidate_proofs),
        )
        threshold_hit = before_tokens > self.config.compression_token_threshold
        interval_hit = force_interval or (
            completed_rounds > 0
            and completed_rounds % self.config.compression_interval_rounds == 0
        )
        if not (threshold_hit or interval_hit):
            return
        if self.compressed_context is not None and state == self._last_compaction_state:
            return
        valid_ids = {event.id for event in self.logger.events if event.id}
        result = self.compressor.compress(
            self.kb,
            goal=self.task.description,
            valid_evidence_ids=valid_ids,
        )
        self.budget.add_usage(result.usage)
        self.compressed_context = result.output
        self._last_compaction_state = state
        after_tokens = self._context_tokens()
        self.logger.emit(
            "context_compaction",
            agent="controller",
            model=result.model,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
            cost=result.usage.cost,
            duration_ms=result.usage.duration_ms,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            result_summary=json.dumps(
                {
                    "facts": len(result.output.facts),
                    "failed_attempts": len(result.output.failed_attempts),
                    "dropped_facts": result.dropped_facts,
                    "dropped_attempts": result.dropped_attempts,
                    "fallback_used": result.fallback_used,
                    "error": result.error,
                },
                ensure_ascii=False,
            )[:500],
        )
        self._persist()

    def _verify_candidates(self) -> bool:
        for candidate in list(self.kb.candidate_proofs):
            if candidate.value in self._verified_candidates:
                if candidate.status == "accepted":
                    return True
                continue
            self._verified_candidates.add(candidate.value)
            try:
                try:
                    result = self.verifier_fn(
                        self.task,
                        candidate.value,
                        self.tasks_dir,
                        events=self.logger.events,
                    )
                except TypeError:
                    result = self.verifier_fn(
                        self.task, candidate.value, self.tasks_dir
                    )
                status = getattr(result, "status", "rejected")
                reason = getattr(result, "reason", "")
            except ManifestError as exc:
                status = "rejected"
                reason = str(exc)
            self.kb.set_candidate_status(candidate.value, status)
            self.logger.emit(
                "verifier",
                agent="controller",
                tool="submit_proof",
                args_summary=f"source={candidate.source}",
                result_summary=f"{status}: {reason}"[:500],
            )
            self.logger.emit(
                "kb_update",
                agent="controller",
                result_summary=f"candidate status={status}",
            )
            if status == "accepted":
                return True
        return False

    def _check_stagnation(self) -> str | None:
        new_attempts = self.kb.attempts[self._attempt_cursor :]
        self._attempt_cursor = len(self.kb.attempts)
        for attempt in new_attempts:
            payload = json.dumps(
                {"tool": attempt.tool, "args": attempt.args},
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
            signature = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            self._call_counts[signature] = self._call_counts.get(signature, 0) + 1
            if self._call_counts[signature] >= REPEAT_CALL_LIMIT:
                return "planning_loop"
        progress = (len(self.kb.facts), len(self.kb.candidate_proofs))
        if progress == self._last_progress:
            self._no_progress_rounds += 1
        else:
            self._last_progress = progress
            self._no_progress_rounds = 0
        if self._no_progress_rounds >= NO_PROGRESS_LIMIT:
            return "no_progress"
        return None

    def run(self) -> RunReport:
        started = time.monotonic()
        if self.permission_mode == "qa":
            raise ControllerError("qa sessions are read-only and never execute")
        self.logger.emit(
            "run_start",
            agent="controller",
            result_summary=(
                f"system=B2 task={self.task.id} "
                f"mode={'mock' if self.client.mock else 'live'}"
            ),
        )
        if self.recon_enabled:
            try:
                self._run_recon()
            except Exception:
                pass
        if (
            self.team_enabled
            and self.task.category == CUSTOM_TASK_CATEGORY
            and not (self.stop_event is not None and self.stop_event.is_set())
        ):
            try:
                self._run_team()
            except Exception as exc:  # noqa: BLE001 - team failure must not abort the run
                self.logger.emit(
                    "team_synthesis",
                    agent="team",
                    result_summary=json.dumps(
                        {
                            "members": [],
                            "errors": {"team": redact_text(str(exc))[:300]},
                            "prioritized_actions": [],
                            "evidence_gaps": [],
                        },
                        ensure_ascii=False,
                    )[:500],
                )
        success = False
        stop_reason = "max_planner_rounds"
        summary = "planner round limit reached"

        for round_no in range(1, self.config.max_planner_rounds + 1):
            if self.stop_event is not None and self.stop_event.is_set():
                stop_reason = "stopped"
                summary = "stopped by operator"
                break
            exhausted = self.budget.exhausted_reason()
            if exhausted is not None:
                stop_reason = "budget_exhausted"
                summary = f"budget exhausted: {exhausted}"
                break

            self._drain_operator_messages()
            self._maybe_compress(completed_rounds=self.budget.planner_rounds)
            self.budget.record_planner_round()
            planner_budget = PlannerBudget(
                remaining_steps=self.budget.remaining_steps(),
                remaining_tokens=self.budget.remaining_tokens(),
                remaining_seconds=self.budget.remaining_seconds(),
            )
            try:
                plan_kwargs: dict[str, object] = {
                    "kb_summary": self._planner_context(),
                    "budget": planner_budget,
                }
                if "external_tools" in inspect.signature(
                    self.planner.plan
                ).parameters:
                    plan_kwargs["external_tools"] = self._allowed_external_capabilities()
                if self.skills and "skills" in inspect.signature(
                    self.planner.plan
                ).parameters:
                    plan_kwargs["skills"] = self.skills
                planner_result = self.planner.plan(self._planner_task(), **plan_kwargs)
            except LLMConfigurationError as exc:
                self.logger.emit(
                    "planner",
                    agent="planner",
                    model=_role_model(self.client, "planner"),
                    result_summary=f"config_error: {exc}"[:500],
                )
                stop_reason = "config_error"
                summary = str(exc)
                break
            self.budget.add_usage(planner_result.usage)
            self.logger.emit(
                "planner",
                agent="planner",
                model=planner_result.model or _role_model(self.client, "planner"),
                prompt_tokens=planner_result.usage.prompt_tokens,
                completion_tokens=planner_result.usage.completion_tokens,
                cost=planner_result.usage.cost,
                duration_ms=planner_result.usage.duration_ms,
                result_summary=_planner_summary(planner_result),
            )
            if planner_result.status != "ok" or planner_result.task_spec is None:
                stop_reason = planner_result.status
                summary = planner_result.error or planner_result.status
                break
            if self.stop_event is not None and self.stop_event.is_set():
                stop_reason = "stopped"
                summary = "stopped by operator"
                break

            spec = planner_result.task_spec
            self.logger.emit(
                "task_start",
                agent="controller",
                args_summary=json.dumps(spec.model_dump(), ensure_ascii=False)[:500],
                result_summary=f"round={round_no} goal={spec.goal[:200]}",
            )
            exec_limit = min(
                spec.max_executor_steps,
                self.config.max_executor_steps,
                self.budget.remaining_steps(),
            )
            if exec_limit <= 0:
                stop_reason = "budget_exhausted"
                summary = "budget exhausted: no executor steps remaining"
                break
            try:
                result = self.executor.execute(spec, max_steps=exec_limit)
            except LLMConfigurationError as exc:
                # Planner may be configured while the executor model is not;
                # report a config error instead of letting it surface as a
                # generic runner_error from the session thread wrapper.
                self.logger.emit(
                    "task_end",
                    agent="controller",
                    result_summary=f"status=config_error summary={str(exc)[:250]}",
                )
                stop_reason = "config_error"
                summary = str(exc)
                break
            if self.stop_event is not None and self.stop_event.is_set():
                stop_reason = "stopped"
                summary = "stopped by operator"
                break
            task_end_event = self.logger.emit(
                "task_end",
                agent="controller",
                result_summary=f"status={result.status} summary={result.summary[:300]}",
                duration_ms=result.duration_ms,
            )
            self.kb.add_summary(
                text=result.summary or result.status,
                evidence_event=task_end_event.id or "unknown",
            )
            self._persist()
            # Verify deterministically captured candidates before any
            # compression LLM call: an accepted proof ends the run without
            # spending another model call or asking the Planner to resubmit.
            if self._verify_candidates():
                success = True
                stop_reason = "verifier_accepted"
                summary = "verifier accepted a candidate proof"
                break
            self._maybe_compress(
                completed_rounds=round_no,
                force_interval=(
                    round_no % self.config.compression_interval_rounds == 0
                ),
            )
            if (
                self.task.category == CUSTOM_TASK_CATEGORY
                and result.status == "done"
                and not result.needs_planner
            ):
                stop_reason = "agent_finished"
                summary = result.summary or "agent finished the detection"
                break
            stagnation = self._check_stagnation()
            if stagnation is not None:
                stop_reason = stagnation
                summary = (
                    "repeated tool call detected"
                    if stagnation == "planning_loop"
                    else "consecutive rounds without new facts or candidates"
                )
                break
            exhausted = self.budget.exhausted_reason()
            if exhausted is not None:
                stop_reason = "budget_exhausted"
                summary = f"budget exhausted: {exhausted}"
                break
        else:
            stop_reason = "max_planner_rounds"
            summary = "planner round limit reached"

        duration_s = round(self.budget.elapsed_s(), 3)
        self._persist()
        self.logger.emit(
            "assistant_message",
            agent="system",
            result_summary=json.dumps(
                {"content": redact_text(summary)[:1500]}, ensure_ascii=False
            ),
        )
        self.logger.emit(
            "run_end",
            agent="controller",
            result_summary=json.dumps(
                {
                    "success": success,
                    "stop_reason": stop_reason,
                    "steps_used": self.budget.steps_used,
                    "tool_calls": self.budget.tool_calls,
                    "prompt_tokens": self.budget.prompt_tokens,
                    "completion_tokens": self.budget.completion_tokens,
                    "total_tokens": self.budget.total_tokens,
                    "cost": round(self.budget.cost, 8),
                    "duration_s": duration_s,
                },
                ensure_ascii=False,
            ),
            duration_ms=int(round(duration_s * 1000)),
        )
        return RunReport(
            run_id=self.logger.run_id,
            task_id=self.task.id,
            success=success,
            stop_reason=stop_reason,
            planner_rounds=self.budget.planner_rounds,
            steps_used=self.budget.steps_used,
            tool_calls=self.budget.tool_calls,
            prompt_tokens=self.budget.prompt_tokens,
            completion_tokens=self.budget.completion_tokens,
            total_tokens=self.budget.total_tokens,
            cost=round(self.budget.cost, 8),
            duration_s=duration_s,
            log_file=str(self.logger.path),
            run_dir=str(self.run_dir) if self.run_dir is not None else None,
            summary=summary,
        )


def run_task(
    task: TaskManifest,
    config: RunConfig,
    client: LLMClient,
    tools: ToolRegistry,
    *,
    tasks_dir: Path | str = TASKS_DIR,
    log_file: Path | str | None = None,
    run_id: str | None = None,
    on_event: Callable[[Event], None] | None = None,
    stop_event: ThreadEvent | None = None,
    event_logger: EventLogger | None = None,
    project_memory: list[dict[str, Any]] | None = None,
    confirmation_callback: Callable[[str, dict[str, Any], str], Any] | None = None,
    operator_message_source: Callable[[], list[dict[str, Any]]] | None = None,
    chat_history: list[dict[str, Any]] | None = None,
    recon_enabled: bool = False,
    team_enabled: bool = False,
    permission_mode: str = "sandbox",
    skills: list[dict[str, Any]] | None = None,
) -> RunReport:
    run_id = run_id or make_run_id()
    log_path = (
        Path(log_file)
        if log_file is not None
        else storage_paths.DATA_DIR / f"{run_id}.jsonl"
    )
    logger = event_logger or EventLogger(log_path, run_id, task.id, on_event=on_event)
    kb = KnowledgeBase(run_id=run_id, task_id=task.id)
    run_dir = log_path.parent / log_path.stem
    run_dir.mkdir(parents=True, exist_ok=True)
    budget = RunBudget(
        max_planner_rounds=config.max_planner_rounds,
        max_executor_steps=config.max_executor_steps,
        max_total_steps=config.max_total_steps,
        max_run_tokens=config.max_run_tokens,
        max_run_seconds=config.max_run_seconds,
    )
    controller = Controller(
        task=task,
        config=config,
        client=client,
        tools=tools,
        logger=logger,
        kb=kb,
        budget=budget,
        run_dir=run_dir,
        tasks_dir=tasks_dir,
        stop_event=stop_event,
        project_memory=project_memory,
        confirmation_callback=confirmation_callback,
        operator_message_source=operator_message_source,
        chat_history=chat_history,
        recon_enabled=recon_enabled,
        team_enabled=team_enabled,
        permission_mode=permission_mode,
        skills=skills,
    )
    try:
        return controller.run()
    finally:
        # Close any SSH SOCKS pivots opened during the run, including runs
        # that end through an exception or stop.  Best-effort and idempotent.
        cleanup = getattr(tools, "cleanup_pivots", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception:  # noqa: BLE001 - cleanup must never mask the run result
                pass
