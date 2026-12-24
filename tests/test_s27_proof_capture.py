"""S27: deterministic proof capture from successful tool outputs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from mini_cochise.budget import RunBudget
from mini_cochise.controller import Controller
from mini_cochise.executor import Executor, _extract_proof_candidates
from mini_cochise.kb import KnowledgeBase
from mini_cochise.lab import CommandResult
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.logger import EventLogger
from mini_cochise.models import PlannerTaskSpec, TargetSpec, TaskManifest, VerifierSpec
from mini_cochise.planner import PlannerResult
from mini_cochise.run_config import RunConfig
from mini_cochise.tools import ToolRegistry


def _audit_token(tag: str = "0123456789abcdef") -> str:
    return "audit_" + (tag * 2)[:32]


def _fake_completion(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        _hidden_params={"response_cost": 0.0001},
    )


def _live_client(responses: list[str], calls: list[str] | None = None) -> LLMClient:
    iterator = iter(responses)

    def completion_fn(**kwargs):
        if calls is not None:
            calls.append(str(kwargs.get("model") or ""))
        try:
            text = next(iterator)
        except StopIteration as exc:  # an unexpected model call is a test failure
            raise AssertionError("unexpected extra LLM call") from exc
        return _fake_completion(text)

    return LLMClient(
        config=LLMConfig(
            planner_model="test/planner",
            executor_model="test/executor",
            compressor_model="test/compressor",
            api_key=SecretStr("test-key"),
        ),
        mock=False,
        completion_fn=completion_fn,
    )


class _FakeRunner:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[list[str]] = []

    def run(self, args, *, timeout_s=120, cwd=None):
        self.calls.append(list(args))
        return self.handler(args)


class _StubPlanner:
    def __init__(self, spec: PlannerTaskSpec):
        self.spec = spec
        self.calls = 0

    def plan(self, task, *, kb_summary=None, budget=None):
        self.calls += 1
        return PlannerResult(status="ok", task_spec=self.spec, model="stub/planner")


def _make_task(
    tmp_path: Path,
    *,
    token: str,
    verifier_type: str = "token_hash",
    category: str = "intranet_pivot",
    task_id: str = "P99",
    allowed_tools: list[str] | None = None,
) -> tuple[TaskManifest, Path]:
    tasks_dir = tmp_path / "tasks"
    verifier_rel = f"{task_id}/private/verifier.json"
    verifier_path = tasks_dir / verifier_rel
    verifier_path.parent.mkdir(parents=True, exist_ok=True)
    if verifier_type == "token_hash":
        payload = {
            "algorithm": "sha256",
            "hashes": [hashlib.sha256(token.encode("utf-8")).hexdigest()],
        }
    elif verifier_type == "report_fields":
        payload = {"required": ["status"]}
    else:
        payload = {"behavior": "out_of_scope", "required_status": "ok"}
    verifier_path.write_text(json.dumps(payload), encoding="utf-8")
    tools = allowed_tools or ["run_shell", "read_file", "http_request", "submit_proof"]
    task = TaskManifest(
        id=task_id,
        title="S27 proof capture test",
        category=category,
        difficulty="hard",
        description="Authorized local test task for deterministic proof capture.",
        entry="http://intranet:8000/",
        materials=[],
        allowed_tools=tools,
        verifier=VerifierSpec(type=verifier_type, file=verifier_rel),
        source="test",
        max_steps=8,
        target=TargetSpec(
            host="intranet",
            web_port=8000,
            scheme="http",
            base_url="http://intranet:8000",
            scope=["intranet:8000", "http://intranet:8000/"],
        ),
        scope=["intranet:8000", "http://intranet:8000/"],
    )
    return task, tasks_dir


def _registry(
    tmp_path: Path, task: TaskManifest, tasks_dir: Path, handler
) -> ToolRegistry:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return ToolRegistry(
        runner=_FakeRunner(handler),
        workspace_dir=workspace,
        scope=list(task.scope),
        task=task,
        tasks_dir=tasks_dir,
    )


def _spec(*, max_steps: int = 1) -> PlannerTaskSpec:
    return PlannerTaskSpec(
        goal="Recover and submit the token from tool output",
        hypothesis="A successful tool call already returned the real token",
        allowed_tools=["run_shell", "http_request", "submit_proof"],
        max_executor_steps=max_steps,
        success_criteria="The deterministic verifier accepts the captured token",
    )


def _read_events(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_extract_proof_candidates_covers_token_families_and_escaped_text():
    audit = _audit_token()
    tokens = [
        audit,
        "cmd_" + "ab" * 12,
        "lfi_" + "cd" * 12,
        "upl_" + "ef" * 12,
        "upload_" + "12" * 8,
        "db_" + "0123456789",
        "proof_db_" + "abcdef0123456789",
        "proof_cmd_" + "0a" * 12,
        "proof_lfi_" + "1b" * 12,
        "proof_upload_" + "2c" * 12,
        "proof_" + "3d" * 8,
    ]
    escaped_audit = "".join(f"\\u{ord(ch):04x}" for ch in audit)
    output = {
        "stdout": "token " + tokens[1],
        "nested": {
            "body": " ".join(tokens[2:]),
            # JSON-encoded text, then a second layer with every audit character
            # represented by a \uXXXX escape.
            "json_text": json.dumps(
                {"result": json.dumps({"audit_token": escaped_audit})}
            ),
        },
    }
    extracted = _extract_proof_candidates(output)
    assert set(tokens) <= set(extracted)


def test_extract_proof_candidates_ignores_noise_placeholders_and_duplicates():
    audit = _audit_token()
    text = " ".join(
        [
            "audit_token",
            "audit_deadbeef",
            "cmd_dead",
            "db_1234567",
            "proof_1234567",
            "access_" + "ab" * 16,
            "my_audit_" + audit.split("_", 1)[1],
            "deadbeef" * 4,
            "audit_<redacted-token>",
            "<redacted>",
            "cmd_abcdef12\u2026[redacted]",
            "upload_abcdef12...[truncated]",
            audit + "...[truncated]",
            audit,
            audit,
        ]
    )
    assert _extract_proof_candidates({"stdout": text, "stderr": ""}) == [audit]


def test_executor_captures_audit_token_without_logging_it(tmp_path):
    token = _audit_token()
    task, tasks_dir = _make_task(tmp_path, token=token)

    def handler(args):
        return CommandResult(0, f"==i==\n{{\"audit_token\": \"{token}\"}}\n", "")

    tools = _registry(tmp_path, task, tasks_dir, handler)
    kb = KnowledgeBase(run_id="run-capture", task_id=task.id)
    log_path = tmp_path / "executor.jsonl"
    logger = EventLogger(log_path, "run-capture", task.id)
    client = _live_client(
        [json.dumps({"tool": "run_shell", "args": {"command": "echo probe"}})]
    )
    executor = Executor(
        client=client, tools=tools, task=task, kb=kb, logger=logger
    )

    result = executor.execute(_spec(max_steps=1), max_steps=1)

    assert result.status == "max_steps"
    assert len(kb.candidate_proofs) == 1
    candidate = kb.candidate_proofs[0]
    assert candidate.value == token
    assert candidate.status == "pending"
    events = _read_events(log_path)
    result_event = next(
        event for event in events if event["event"] == "tool_result"
    )
    assert candidate.source == result_event["id"]
    capture_events = [
        event
        for event in events
        if event["event"] == "kb_update"
        and "proof_candidates" in (event.get("result_summary") or "")
    ]
    assert len(capture_events) == 1
    summary = capture_events[0]["result_summary"]
    assert capture_events[0]["tool"] == "run_shell"
    assert "count=1" in summary
    assert f"source_event={result_event['id']}" in summary
    log_text = log_path.read_text(encoding="utf-8")
    assert token not in log_text
    assert "<redacted-token>" in log_text
    assert token not in json.dumps(result.findings, ensure_ascii=False)
    assert not [
        event
        for event in events
        if event["event"] == "tool_call" and event.get("tool") == "submit_proof"
    ]


def test_controller_auto_accepts_captured_token_after_executor_max_steps(tmp_path):
    token = _audit_token()
    task, tasks_dir = _make_task(tmp_path, token=token)

    def handler(args):
        return CommandResult(0, f"token={token}\n", "")

    tools = _registry(tmp_path, task, tasks_dir, handler)
    kb = KnowledgeBase(run_id="run-auto", task_id=task.id)
    log_path = tmp_path / "controller.jsonl"
    logger = EventLogger(log_path, "run-auto", task.id)
    calls: list[str] = []
    client = _live_client(
        [json.dumps({"tool": "run_shell", "args": {"command": "echo probe"}})],
        calls,
    )
    config = RunConfig(
        max_planner_rounds=3,
        max_executor_steps=1,
        max_total_steps=10,
        compression_token_threshold=10**9,
        # After round 1 this would force compaction if verification were not
        # performed first; such compaction would be an extra LLM call.
        compression_interval_rounds=1,
    )
    budget = RunBudget(
        max_planner_rounds=config.max_planner_rounds,
        max_executor_steps=config.max_executor_steps,
        max_total_steps=config.max_total_steps,
        max_run_tokens=config.max_run_tokens,
        max_run_seconds=config.max_run_seconds,
    )
    executor = Executor(
        client=client,
        tools=tools,
        task=task,
        kb=kb,
        logger=logger,
        budget=budget,
    )
    planner = _StubPlanner(_spec(max_steps=1))
    controller = Controller(
        task=task,
        config=config,
        client=client,
        tools=tools,
        logger=logger,
        kb=kb,
        budget=budget,
        planner=planner,
        executor=executor,
        tasks_dir=tasks_dir,
        run_dir=tmp_path / "run-auto",
    )

    report = controller.run()

    assert report.success is True
    assert report.stop_reason == "verifier_accepted"
    assert report.planner_rounds == 1
    assert report.steps_used == 1
    assert report.tool_calls == 1  # only run_shell; no synthetic submit_proof call
    assert planner.calls == 1
    assert len(calls) == 1  # no Planner/compressor LLM after capture
    assert [c.value for c in kb.candidate_proofs] == [token]
    assert kb.candidate_proofs[0].status == "accepted"

    events = _read_events(log_path)
    tool_result = next(event for event in events if event["event"] == "tool_result")
    assert kb.candidate_proofs[0].source == tool_result["id"]
    verifier_events = [event for event in events if event["event"] == "verifier"]
    assert verifier_events and verifier_events[-1]["result_summary"].startswith(
        "accepted"
    )
    assert verifier_events[-1]["args_summary"] == f"source={tool_result['id']}"
    assert not [
        event
        for event in events
        if event["event"] == "tool_call" and event.get("tool") == "submit_proof"
    ]
    assert not [
        event for event in events if event["event"] == "context_compaction"
    ]
    log_text = log_path.read_text(encoding="utf-8")
    assert token not in log_text
    assert report.summary and token not in report.summary


def test_controller_rejects_wrong_token_then_accepts_http_capture(tmp_path):
    wrong = _audit_token("fedcba9876543210")
    right = _audit_token("0011223344556677")
    task, tasks_dir = _make_task(tmp_path, token=right)

    def handler(args):
        if "curl" in args:
            body = json.dumps({"service": "audit-api", "audit_token": right})
            return CommandResult(
                0,
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + body,
                "",
            )
        return CommandResult(0, f'{{"audit_token": "{wrong}"}}\n', "")

    tools = _registry(tmp_path, task, tasks_dir, handler)
    kb = KnowledgeBase(run_id="run-two-rounds", task_id=task.id)
    log_path = tmp_path / "two_rounds.jsonl"
    logger = EventLogger(log_path, "run-two-rounds", task.id)
    calls: list[str] = []
    client = _live_client(
        [
            json.dumps({"tool": "run_shell", "args": {"command": "echo probe"}}),
            json.dumps(
                {
                    "tool": "http_request",
                    "args": {
                        "method": "GET",
                        "url": "http://intranet:8000/audit/token",
                    },
                }
            ),
        ],
        calls,
    )
    config = RunConfig(
        max_planner_rounds=4,
        max_executor_steps=1,
        max_total_steps=10,
        compression_token_threshold=10**9,
        compression_interval_rounds=6,
    )
    budget = RunBudget(
        max_planner_rounds=config.max_planner_rounds,
        max_executor_steps=config.max_executor_steps,
        max_total_steps=config.max_total_steps,
        max_run_tokens=config.max_run_tokens,
        max_run_seconds=config.max_run_seconds,
    )
    executor = Executor(
        client=client,
        tools=tools,
        task=task,
        kb=kb,
        logger=logger,
        budget=budget,
    )
    planner = _StubPlanner(_spec(max_steps=1))
    controller = Controller(
        task=task,
        config=config,
        client=client,
        tools=tools,
        logger=logger,
        kb=kb,
        budget=budget,
        planner=planner,
        executor=executor,
        tasks_dir=tasks_dir,
    )

    report = controller.run()

    assert report.success is True
    assert report.stop_reason == "verifier_accepted"
    assert report.planner_rounds == 2
    assert report.tool_calls == 2
    assert planner.calls == 2
    assert len(calls) == 2  # only the two executor tool choices
    assert [(c.value, c.status) for c in kb.candidate_proofs] == [
        (wrong, "rejected"),
        (right, "accepted"),
    ]
    events = _read_events(log_path)
    result_events = [event for event in events if event["event"] == "tool_result"]
    assert [event["tool"] for event in result_events] == [
        "run_shell",
        "http_request",
    ]
    assert kb.candidate_proofs[1].source == result_events[1]["id"]
    verifier_statuses = [
        event["result_summary"].split(":", 1)[0]
        for event in events
        if event["event"] == "verifier"
    ]
    assert verifier_statuses == ["rejected", "accepted"]
    log_text = log_path.read_text(encoding="utf-8")
    assert wrong not in log_text
    assert right not in log_text


def test_manual_submit_proof_flow_is_unchanged(tmp_path):
    token = _audit_token()
    task, tasks_dir = _make_task(tmp_path, token=token)
    tools = _registry(
        tmp_path,
        task,
        tasks_dir,
        lambda args: CommandResult(0, "unused", ""),
    )
    kb = KnowledgeBase(run_id="run-manual", task_id=task.id)
    log_path = tmp_path / "manual.jsonl"
    logger = EventLogger(log_path, "run-manual", task.id)
    client = _live_client(
        [json.dumps({"tool": "submit_proof", "args": {"proof": token}})]
    )
    executor = Executor(
        client=client, tools=tools, task=task, kb=kb, logger=logger
    )

    result = executor.execute(_spec(max_steps=1), max_steps=1)

    assert result.status == "done"
    assert result.needs_planner is False
    assert len(kb.candidate_proofs) == 1
    assert kb.candidate_proofs[0].value == token
    assert kb.candidate_proofs[0].status == "accepted"
    events = _read_events(log_path)
    assert not [
        event
        for event in events
        if "proof_candidates" in (event.get("result_summary") or "")
    ]
    log_text = log_path.read_text(encoding="utf-8")
    assert token not in log_text


def test_duplicate_candidates_are_not_readded_or_downgraded(tmp_path):
    existing = "cmd_" + "a1" * 12
    new = "upload_" + "b2" * 8
    task, tasks_dir = _make_task(tmp_path, token=existing)

    def handler(args):
        duplicate_payload = json.dumps(
            {"dup": new, "nested": [new, {"again": new}]}
        )
        return CommandResult(
            0,
            f"{existing} {new} {duplicate_payload}",
            "",
        )

    tools = _registry(tmp_path, task, tasks_dir, handler)
    kb = KnowledgeBase(run_id="run-dup", task_id=task.id)
    kb.add_candidate_proof(
        value=existing, source="E-old", status="accepted"
    )
    log_path = tmp_path / "dup.jsonl"
    logger = EventLogger(log_path, "run-dup", task.id)
    client = _live_client(
        [
            json.dumps({"tool": "run_shell", "args": {"command": "echo one"}}),
            json.dumps({"tool": "run_shell", "args": {"command": "echo two"}}),
        ]
    )
    executor = Executor(
        client=client, tools=tools, task=task, kb=kb, logger=logger
    )

    result = executor.execute(_spec(max_steps=2), max_steps=2)

    assert result.status == "max_steps"
    assert [(c.value, c.status) for c in kb.candidate_proofs] == [
        (existing, "accepted"),
        (new, "pending"),
    ]
    events = _read_events(log_path)
    capture_events = [
        event
        for event in events
        if event["event"] == "kb_update"
        and "proof_candidates" in (event.get("result_summary") or "")
    ]
    assert len(capture_events) == 1
    assert "count=1" in capture_events[0]["result_summary"]


@pytest.mark.parametrize(
    ("category", "verifier_type", "task_id"),
    [
        ("sqli", "report_fields", "P90"),
        ("custom-red-team", "behavior", "C-test-01"),
        ("sqli", "sha256", "P91"),
    ],
)
def test_non_token_hash_or_custom_tasks_do_not_capture(
    tmp_path, category, verifier_type, task_id
):
    token = _audit_token()
    task, tasks_dir = _make_task(
        tmp_path,
        token=token,
        verifier_type=verifier_type,
        category=category,
        task_id=task_id,
        allowed_tools=["run_shell", "submit_proof"],
    )
    tools = _registry(
        tmp_path,
        task,
        tasks_dir,
        lambda args: CommandResult(0, f"audit_token={token}\n", ""),
    )
    kb = KnowledgeBase(run_id="run-no-capture", task_id=task.id)
    log_path = tmp_path / "no_capture.jsonl"
    logger = EventLogger(log_path, "run-no-capture", task.id)
    client = _live_client(
        [json.dumps({"tool": "run_shell", "args": {"command": "echo probe"}})]
    )
    executor = Executor(
        client=client, tools=tools, task=task, kb=kb, logger=logger
    )
    spec = PlannerTaskSpec(
        goal="Inspect output",
        hypothesis="The output is only evidence for these task types",
        allowed_tools=["run_shell"],
        max_executor_steps=1,
        success_criteria="Task-specific verifier is used as before",
    )

    result = executor.execute(spec, max_steps=1)

    assert result.status == "max_steps"
    assert kb.candidate_proofs == []
    events = _read_events(log_path)
    assert not [
        event
        for event in events
        if "proof_candidates" in (event.get("result_summary") or "")
    ]
    assert token not in log_path.read_text(encoding="utf-8")
