import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from mini_cochise.budget import RunBudget
from mini_cochise.cli import main
from mini_cochise.controller import Controller, run_task
from mini_cochise.executor import Executor
from mini_cochise.kb import KnowledgeBase
from mini_cochise.lab import CommandResult
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.logger import EventLogger
from mini_cochise.models import ExecutionResult, PlannerTaskSpec, ToolResult
from mini_cochise.planner import Planner, PlannerResult
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import load_task

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"
from mini_cochise.tools import ToolRegistry

REQUIRED_S5_EVENTS = {
    "run_start",
    "planner",
    "task_start",
    "tool_call",
    "tool_result",
    "kb_update",
    "verifier",
    "task_end",
    "run_end",
}


class FakeRunner:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def run(self, args, *, timeout_s=120, cwd=None):
        self.calls.append(list(args))
        return self.handler(args)


def _fake_completion(text: str, cost: float = 0.0001):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        _hidden_params={"response_cost": cost},
    )


def _live_executor_client(responses: list[str], captured: list[list[dict]]):
    iterator = iter(responses)

    def completion_fn(**kwargs):
        captured.append(kwargs["messages"])
        return _fake_completion(next(iterator))

    return LLMClient(
        config=LLMConfig(
            executor_model="test/executor",
            planner_model="test/planner",
            api_key=SecretStr("test-key"),
        ),
        mock=False,
        completion_fn=completion_fn,
    )


def _read_log(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_run_task_mock_t00_completes_and_logs_required_events(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    log_path = tmp_path / "run.jsonl"
    tools = ToolRegistry.for_task(
        task,
        workspace_dir=SYNTHETIC_TASKS_DIR / "T00" / "workspace",
        tasks_dir=SYNTHETIC_TASKS_DIR,
    )
    report = run_task(
        task,
        RunConfig(),
        LLMClient(mock=True),
        tools,
        tasks_dir=SYNTHETIC_TASKS_DIR,
        log_file=log_path,
        run_id="run-test-t00",
    )
    assert report.success is True
    assert report.stop_reason == "verifier_accepted"
    assert report.planner_rounds == 1
    assert report.steps_used >= 2
    assert report.tool_calls >= 2
    events = _read_log(log_path)
    event_names = {event["event"] for event in events}
    assert REQUIRED_S5_EVENTS <= event_names
    assert any(
        event["event"] == "verifier" and event["result_summary"].startswith("accepted")
        for event in events
    )
    assert all(event["run_id"] == "run-test-t00" for event in events)
    log_text = log_path.read_text(encoding="utf-8")
    proof = base64.b64decode(
        (SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text()
    ).decode().strip()
    assert proof not in log_text


def test_executor_tool_error_retry_changes_args_and_succeeds(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    candidate = base64.b64decode(
        (SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text()
    ).decode().strip()

    def runner_handler(args):
        command = args[-1].split("&&", 1)[-1] if args and args[-1] else ""
        if "bad" in command:
            return CommandResult(1, "", "boom")
        return CommandResult(0, "ok", "")

    runner = FakeRunner(runner_handler)
    log_path = tmp_path / "executor.jsonl"
    kb = KnowledgeBase(run_id="run-1", task_id="T00")
    logger = EventLogger(log_path, "run-1", "T00")
    captured: list[list[dict]] = []
    client = _live_executor_client(
        [
            json.dumps({"tool": "run_shell", "args": {"command": "bad-cmd"}}),
            json.dumps({"tool": "run_shell", "args": {"command": "good-cmd"}}),
            json.dumps({"tool": "submit_proof", "args": {"proof": candidate}}),
        ],
        captured,
    )
    tools = ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path,
        scope=[],
        task=task,
        tasks_dir=SYNTHETIC_TASKS_DIR,
    )
    executor = Executor(
        client=client,
        tools=tools,
        task=task,
        kb=kb,
        logger=logger,
    )
    spec = PlannerTaskSpec(
        goal="Recover and submit the proof",
        hypothesis="local tools can recover it",
        allowed_tools=["run_shell", "submit_proof"],
        max_executor_steps=3,
        success_criteria="verifier accepts the proof",
    )
    result = executor.execute(spec, max_steps=3)
    assert result.status == "done"
    assert result.needs_planner is False
    assert len(result.attempts) == 3
    assert result.attempts[0].ok is False
    assert result.attempts[1].ok is True
    assert result.attempts[2].output["status"] == "accepted"
    assert len(captured) == 3
    assert '"ok": false' in captured[1][-1]["content"]
    assert len(kb.attempts) == 3
    assert kb.candidate_proofs and kb.candidate_proofs[0].status == "accepted"
    assert any(entry.error for entry in kb.attempts)
    events = _read_log(log_path)
    assert sum(1 for event in events if event["event"] == "tool_call") == 3
    assert sum(1 for event in events if event["event"] == "tool_result") == 3


def test_executor_stops_after_two_failed_tool_attempts(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    runner = FakeRunner(lambda args: CommandResult(1, "", "always-fails"))
    captured: list[list[dict]] = []
    client = _live_executor_client(
        [
            json.dumps({"tool": "run_shell", "args": {"command": "bad-1"}}),
            json.dumps({"tool": "run_shell", "args": {"command": "bad-2"}}),
        ],
        captured,
    )
    kb = KnowledgeBase(run_id="run-2", task_id="T00")
    logger = EventLogger(tmp_path / "executor_fail.jsonl", "run-2", "T00")
    tools = ToolRegistry(runner=runner, workspace_dir=tmp_path, task=task, tasks_dir=SYNTHETIC_TASKS_DIR)
    executor = Executor(client=client, tools=tools, task=task, kb=kb, logger=logger)
    spec = PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell"],
        max_executor_steps=3,
        success_criteria="criteria",
    )
    result = executor.execute(spec, max_steps=3)
    assert result.status == "failed"
    assert result.needs_planner is True
    assert result.steps_used == 2
    assert len(result.attempts) == 2
    assert all(attempt.ok is False for attempt in result.attempts)
    assert "tool error persisted after one retry" in result.summary
    assert len(captured) == 2
    assert len(kb.attempts) == 2


def test_executor_rejects_retry_with_identical_args(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    runner = FakeRunner(lambda args: CommandResult(1, "", "boom"))
    captured: list[list[dict]] = []
    same_call = json.dumps({"tool": "run_shell", "args": {"command": "same"}})
    client = _live_executor_client([same_call, same_call], captured)
    kb = KnowledgeBase(run_id="run-3", task_id="T00")
    logger = EventLogger(tmp_path / "executor_same.jsonl", "run-3", "T00")
    tools = ToolRegistry(runner=runner, workspace_dir=tmp_path, task=task, tasks_dir=SYNTHETIC_TASKS_DIR)
    executor = Executor(client=client, tools=tools, task=task, kb=kb, logger=logger)
    spec = PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell"],
        max_executor_steps=3,
        success_criteria="criteria",
    )
    result = executor.execute(spec, max_steps=3)
    assert result.status == "failed"
    assert "must change tool arguments" in result.summary
    assert result.steps_used == 1
    assert len(kb.attempts) == 1


class _StubPlanner:
    def __init__(self, spec: PlannerTaskSpec):
        self.spec = spec
        self.calls = 0

    def plan(self, task, *, kb_summary="", budget=None):
        self.calls += 1
        return PlannerResult(status="ok", task_spec=self.spec, model="stub/planner")


class _RepeatedCallExecutor:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self.calls = 0

    def execute(self, spec, *, max_steps=None):
        self.calls += 1
        self.kb.add_attempt(
            tool="run_shell",
            args={"command": "same-command"},
            result="error: boom",
            error="boom",
            evidence_event="E1",
        )
        return ExecutionResult(
            status="failed",
            findings=[],
            attempts=[],
            summary="repeated call",
            needs_planner=True,
            steps_used=1,
        )


class _NoProgressExecutor:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self.calls = 0

    def execute(self, spec, *, max_steps=None):
        self.calls += 1
        self.kb.add_attempt(
            tool="run_shell",
            args={"command": f"different-{self.calls}"},
            result="error: boom",
            error="boom",
            evidence_event="E1",
        )
        return ExecutionResult(
            status="failed",
            findings=[],
            attempts=[],
            summary="no progress",
            needs_planner=True,
            steps_used=1,
        )


def _controller(task, log_path, *, config, planner, executor, kb=None):
    kb = kb or KnowledgeBase(run_id="run-ctrl", task_id=task.id)
    logger = EventLogger(log_path, "run-ctrl", task.id)
    budget = RunBudget(
        max_planner_rounds=config.max_planner_rounds,
        max_executor_steps=config.max_executor_steps,
        max_total_steps=config.max_total_steps,
        max_run_tokens=config.max_run_tokens,
        max_run_seconds=config.max_run_seconds,
    )
    dummy_tools = ToolRegistry.for_task(
        task, workspace_dir=SYNTHETIC_TASKS_DIR / task.id / "workspace", tasks_dir=SYNTHETIC_TASKS_DIR
    )
    return Controller(
        task=task,
        config=config,
        client=LLMClient(mock=True),
        tools=dummy_tools,
        logger=logger,
        kb=kb,
        budget=budget,
        planner=planner,
        executor=executor,
    )


def test_controller_stops_repeated_tool_call(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    spec = PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell", "submit_proof"],
        max_executor_steps=2,
        success_criteria="criteria",
    )
    kb = KnowledgeBase(run_id="run-ctrl", task_id="T00")
    controller = _controller(
        task,
        tmp_path / "repeat.jsonl",
        config=RunConfig(max_planner_rounds=6, max_total_steps=25),
        planner=_StubPlanner(spec),
        executor=_RepeatedCallExecutor(kb),
        kb=kb,
    )
    report = controller.run()
    assert report.success is False
    assert report.stop_reason == "planning_loop"
    assert report.planner_rounds == 3
    assert "repeated tool call" in report.summary


def test_controller_stops_consecutive_no_progress(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    spec = PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell", "submit_proof"],
        max_executor_steps=2,
        success_criteria="criteria",
    )
    kb = KnowledgeBase(run_id="run-ctrl", task_id="T00")
    controller = _controller(
        task,
        tmp_path / "no_progress.jsonl",
        config=RunConfig(max_planner_rounds=6, max_total_steps=25),
        planner=_StubPlanner(spec),
        executor=_NoProgressExecutor(kb),
        kb=kb,
    )
    report = controller.run()
    assert report.success is False
    assert report.stop_reason == "no_progress"
    assert report.planner_rounds == 3
    assert "consecutive rounds" in report.summary


def test_controller_respects_max_total_steps(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    tools = ToolRegistry.for_task(
        task, workspace_dir=SYNTHETIC_TASKS_DIR / "T00" / "workspace", tasks_dir=SYNTHETIC_TASKS_DIR
    )
    report = run_task(
        task,
        RunConfig().with_max_steps(1),
        LLMClient(mock=True),
        tools,
        tasks_dir=SYNTHETIC_TASKS_DIR,
        log_file=tmp_path / "budget.jsonl",
        run_id="run-budget",
    )
    assert report.success is False
    assert report.stop_reason == "budget_exhausted"
    assert report.steps_used == 1


def test_cli_run_mock_completes_t00(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mini_cochise.tasks.TASKS_DIR", SYNTHETIC_TASKS_DIR)
    monkeypatch.setattr("mini_cochise.cli.TASKS_DIR", SYNTHETIC_TASKS_DIR)
    config_path = Path(__file__).resolve().parents[1] / "configs" / "demo.yaml"
    log_path = tmp_path / "run.jsonl"
    code = main(
        [
            "run",
            "--task",
            "T00",
            "--config",
            str(config_path),
            "--mock",
            "--log-file",
            str(log_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "success: True" in captured.out
    assert "stop_reason: verifier_accepted" in captured.out
    assert log_path.is_file()


def test_cli_run_live_without_key_exits_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    config_path = Path(__file__).resolve().parents[1] / "configs" / "demo.yaml"
    monkeypatch.setenv("PLANNER_MODEL", "test/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "test/executor")
    monkeypatch.delenv("LITELLM_API_KEY", raising=False)
    code = main(
        [
            "run",
            "--task",
            "P01",
            "--config",
            str(config_path),
            "--live",
            "--log-file",
            str(tmp_path / "run.jsonl"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "LITELLM_API_KEY is not set" in captured.err
    assert "Traceback" not in captured.err
