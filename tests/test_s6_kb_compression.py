import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from mini_cochise.budget import RunBudget
from mini_cochise.compressor import Compressor
from mini_cochise.controller import Controller, run_task
from mini_cochise.kb import KnowledgeBase
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.logger import EventLogger
from mini_cochise.models import ExecutionResult, PlannerTaskSpec
from mini_cochise.planner import PlannerResult
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import load_task

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"
from mini_cochise.tools import ToolRegistry


def _read_log(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _fake_completion(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=33, completion_tokens=11, total_tokens=44),
        _hidden_params={"response_cost": 0.0002},
    )


def test_knowledge_base_queries_persistence_and_deduplication(tmp_path):
    kb = KnowledgeBase(run_id="run-kb", task_id="T00")
    f1 = kb.add_fact(
        type="artifact",
        value={"path": "encoded.txt", "note": "alpha"},
        evidence_event="E2",
        confidence=0.9,
    )
    f2 = kb.add_fact(
        type="service",
        value={"url": "http://target:8080"},
        evidence_event="E3",
    )
    a1 = kb.add_attempt(
        tool="run_shell",
        args={"command": "ls"},
        result="error: boom",
        error="boom",
        evidence_event="E4",
    )
    kb.add_attempt(
        tool="run_shell",
        args={"command": "ls"},
        result="error: boom",
        error="boom",
        evidence_event="E5",
    )
    a3 = kb.add_attempt(
        tool="read_file",
        args={"path": "encoded.txt"},
        result="ok",
        error=None,
        evidence_event="E6",
    )
    kb.add_candidate_proof(value="candidate-token", source="E7")
    kb.add_summary(text="first round summary", evidence_event="E8")

    assert kb.query_facts(fact_type="artifact") == [f1]
    assert kb.query_facts(keyword="alpha") == [f1]
    assert kb.query_facts(limit=1) == [f2]
    assert kb.query_attempts(tool="run_shell", failed_only=True) == [a1, kb.attempts[1]]
    assert kb.query_attempts(keyword="boom") == [a1, kb.attempts[1]]
    assert kb.recent_facts(1) == [f2]
    assert kb.recent_attempts(1) == [a3]
    assert len(kb.recent_summaries(3)) == 1
    assert kb.count_identical_attempts("run_shell", {"command": "ls"}) == 2
    assert kb.unique_failed_attempts() == [a1]

    planner_context = kb.planner_context(goal="recover proof")
    assert planner_context["goal"] == "recover proof"
    assert len(planner_context["verified_facts"]) == 2
    assert len(planner_context["failed_attempts"]) == 1
    assert planner_context["failed_attempts"][0]["evidence_event"] == "E4"
    assert all("evidence_event" in fact for fact in planner_context["verified_facts"])

    save_path = tmp_path / "run-kb" / "kb.json"
    kb.save(save_path)
    loaded = KnowledgeBase.load(save_path)
    assert loaded == kb


def test_compressor_mock_preserves_facts_and_deduplicates_failures():
    kb = KnowledgeBase(run_id="run-c", task_id="T00")
    kb.add_fact(type="artifact", value={"path": "a"}, evidence_event="E1", confidence=0.9)
    kb.add_fact(type="artifact", value={"path": "a"}, evidence_event="E2", confidence=0.8)
    kb.add_fact(type="service", value={"url": "http://x"}, evidence_event="E3")
    kb.add_attempt(
        tool="run_shell", args={"command": "same"}, result="error: boom",
        error="boom", evidence_event="E4",
    )
    kb.add_attempt(
        tool="run_shell", args={"command": "same"}, result="error: boom",
        error="boom", evidence_event="E5",
    )
    kb.add_attempt(
        tool="read_file", args={"path": "missing"}, result="error: not found",
        error="not found", evidence_event="E6",
    )
    compressor = Compressor(LLMClient(mock=True))
    result = compressor.compress(kb, goal="find proof")
    assert result.fallback_used is False
    assert len(result.output.facts) == 2
    assert {fact.evidence_event for fact in result.output.facts} == {"E1", "E3"}
    assert len(result.output.failed_attempts) == 2
    assert result.output.failed_attempts[0].evidence_event == "E4"
    assert result.output.failed_attempts[1].evidence_event == "E6"
    assert result.output.next_hints


def test_compressor_live_filters_untraceable_evidence_and_dedupes():
    kb = KnowledgeBase(run_id="run-c2", task_id="T00")
    kb.add_fact(type="artifact", value={"x": 1}, evidence_event="E2", confidence=0.7)
    kb.add_attempt(
        tool="run_shell", args={"command": "ls"}, result="error: boom",
        error="boom", evidence_event="E4",
    )
    payload = {
        "facts": [
            {"type": "artifact", "value": {"x": 1}, "evidence_event": "E2", "confidence": 0.7},
            {"type": "fabricated", "value": {"x": 2}, "evidence_event": "E999", "confidence": 0.9},
            {"type": "artifact", "value": {"x": 1}, "evidence_event": "E2", "confidence": 0.7},
        ],
        "failed_attempts": [
            {"tool": "run_shell", "args": {"command": "ls"}, "result": "error: boom",
             "error": "boom", "evidence_event": "E4"},
            {"tool": "fake", "args": {}, "result": "x", "error": "lost", "evidence_event": "E999"},
        ],
        "next_hints": ["try another path"],
        "open_questions": ["is there another file?"],
    }
    captured = {}

    def completion_fn(**kwargs):
        captured.update(kwargs)
        return _fake_completion(json.dumps(payload))

    client = LLMClient(
        config=LLMConfig(
            compressor_model="test/compressor",
            api_key=SecretStr("test-key"),
        ),
        mock=False,
        completion_fn=completion_fn,
    )
    result = Compressor(client).compress(kb, goal="find proof")
    assert result.fallback_used is False
    assert result.dropped_facts == 1
    assert result.dropped_attempts == 1
    assert len(result.output.facts) == 1
    assert result.output.facts[0].evidence_event == "E2"
    assert len(result.output.failed_attempts) == 1
    assert result.output.failed_attempts[0].evidence_event == "E4"
    assert result.output.next_hints == ["try another path"]
    assert result.output.open_questions == ["is there another file?"]
    assert result.usage.total_tokens == 44
    assert captured["model"] == "test/compressor"


def test_compressor_live_invalid_json_falls_back_to_traceable_context():
    kb = KnowledgeBase(run_id="run-c3", task_id="T00")
    kb.add_fact(type="artifact", value={"x": 1}, evidence_event="E2")
    client = LLMClient(
        config=LLMConfig(
            compressor_model="test/compressor",
            api_key=SecretStr("test-key"),
        ),
        mock=False,
        completion_fn=lambda **kwargs: _fake_completion("not json"),
    )
    result = Compressor(client).compress(kb, goal="goal")
    assert result.fallback_used is True
    assert result.error
    assert len(result.output.facts) == 1
    assert result.output.facts[0].evidence_event == "E2"


class _CapturePlanner:
    def __init__(self, spec: PlannerTaskSpec):
        self.spec = spec
        self.kb_summaries: list[dict] = []

    def plan(self, task, *, kb_summary="", budget=None):
        self.kb_summaries.append(kb_summary)
        return PlannerResult(status="ok", task_spec=self.spec, model="stub/planner")


class _FactsExecutor:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self.calls = 0

    def execute(self, spec, *, max_steps=None):
        self.calls += 1
        self.kb.add_fact(
            type="artifact",
            value={"key": "important-fact", "round": self.calls},
            evidence_event=f"E{self.calls}",
            confidence=0.9,
        )
        self.kb.add_attempt(
            tool="run_shell",
            args={"command": "same-command"},
            result="error: boom",
            error="boom",
            evidence_event=f"E{self.calls}",
        )
        return ExecutionResult(
            status="incomplete",
            summary=f"round {self.calls} summary",
            needs_planner=True,
            steps_used=0,
        )


def _spec():
    return PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell", "submit_proof"],
        max_executor_steps=2,
        success_criteria="criteria",
    )


def test_controller_compacts_on_threshold_and_preserves_key_fact(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    config = RunConfig(
        max_planner_rounds=2,
        max_executor_steps=4,
        max_total_steps=8,
        max_run_tokens=100000,
        max_run_seconds=100,
        compression_token_threshold=1,
        compression_interval_rounds=6,
    )
    kb = KnowledgeBase(run_id="run-compact", task_id="T00")
    log_path = tmp_path / "compact.jsonl"
    logger = EventLogger(log_path, "run-compact", "T00")
    budget = RunBudget(
        max_planner_rounds=2,
        max_executor_steps=4,
        max_total_steps=8,
        max_run_tokens=100000,
        max_run_seconds=100,
    )
    planner = _CapturePlanner(_spec())
    executor = _FactsExecutor(kb)
    run_dir = tmp_path / "run-compact"
    controller = Controller(
        task=task,
        config=config,
        client=LLMClient(mock=True),
        tools=ToolRegistry.for_task(
            task, workspace_dir=SYNTHETIC_TASKS_DIR / "T00/workspace", tasks_dir=SYNTHETIC_TASKS_DIR
        ),
        logger=logger,
        kb=kb,
        budget=budget,
        planner=planner,
        executor=executor,
        run_dir=run_dir,
    )
    report = controller.run()
    assert report.stop_reason == "max_planner_rounds"
    assert len(planner.kb_summaries) == 2
    first_context, second_context = planner.kb_summaries
    assert first_context["verified_facts"] == []
    assert "next_hints" in second_context
    assert "open_questions" in second_context
    values = [fact["value"] for fact in second_context["verified_facts"]]
    assert any("important-fact" in str(value) for value in values)
    assert all(fact["evidence_event"] for fact in second_context["verified_facts"])
    assert second_context["recent_summaries"]
    events = _read_log(log_path)
    compactions = [event for event in events if event["event"] == "context_compaction"]
    assert compactions
    assert compactions[0]["before_tokens"] is not None
    assert compactions[0]["after_tokens"] is not None
    assert (run_dir / "kb.json").is_file()
    persisted = KnowledgeBase.load(run_dir / "kb.json")
    assert any("important-fact" in str(fact.value) for fact in persisted.facts)
    assert all(fact.evidence_event for fact in persisted.facts)


class _UniqueFactsExecutor:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        self.calls = 0

    def execute(self, spec, *, max_steps=None):
        self.calls += 1
        self.kb.add_fact(
            type="artifact",
            value={"key": f"fact-{self.calls}"},
            evidence_event=f"E{self.calls}",
        )
        self.kb.add_attempt(
            tool="run_shell",
            args={"command": f"unique-{self.calls}"},
            result="error: boom",
            error="boom",
            evidence_event=f"E{self.calls}",
        )
        return ExecutionResult(
            status="incomplete",
            summary=f"round {self.calls}",
            needs_planner=True,
            steps_used=0,
        )


def test_controller_compacts_every_six_rounds(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    config = RunConfig(
        max_planner_rounds=6,
        max_executor_steps=4,
        max_total_steps=12,
        max_run_tokens=100000,
        max_run_seconds=100,
        compression_token_threshold=10**9,
        compression_interval_rounds=6,
    )
    kb = KnowledgeBase(run_id="run-six", task_id="T00")
    log_path = tmp_path / "six.jsonl"
    logger = EventLogger(log_path, "run-six", "T00")
    budget = RunBudget(
        max_planner_rounds=6,
        max_executor_steps=4,
        max_total_steps=12,
        max_run_tokens=100000,
        max_run_seconds=100,
    )
    controller = Controller(
        task=task,
        config=config,
        client=LLMClient(mock=True),
        tools=ToolRegistry.for_task(
            task, workspace_dir=SYNTHETIC_TASKS_DIR / "T00/workspace", tasks_dir=SYNTHETIC_TASKS_DIR
        ),
        logger=logger,
        kb=kb,
        budget=budget,
        planner=_CapturePlanner(_spec()),
        executor=_UniqueFactsExecutor(kb),
    )
    report = controller.run()
    assert report.planner_rounds == 6
    events = _read_log(log_path)
    compactions = [event for event in events if event["event"] == "context_compaction"]
    assert len(compactions) >= 1
    assert compactions[-1]["before_tokens"] is not None
    assert compactions[-1]["after_tokens"] is not None


def test_run_task_persists_kb_to_run_directory(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    log_path = tmp_path / "t00.jsonl"
    report = run_task(
        task,
        RunConfig(),
        LLMClient(mock=True),
        ToolRegistry.for_task(
            task, workspace_dir=SYNTHETIC_TASKS_DIR / "T00/workspace", tasks_dir=SYNTHETIC_TASKS_DIR
        ),
        tasks_dir=SYNTHETIC_TASKS_DIR,
        log_file=log_path,
        run_id="run-persist",
    )
    assert report.success is True
    assert report.run_dir is not None
    kb_path = Path(report.run_dir) / "kb.json"
    assert kb_path.is_file()
    persisted = KnowledgeBase.load(kb_path)
    assert persisted.facts
    assert persisted.attempts
    assert persisted.summaries
    assert all(fact.evidence_event for fact in persisted.facts)
    assert all(attempt.evidence_event for attempt in persisted.attempts)


def test_compressor_prompt_contains_required_schema():
    prompt_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "mini_cochise"
        / "prompts"
        / "compressor.md"
    )
    assert prompt_path.is_file()
    text = prompt_path.read_text(encoding="utf-8")
    for field in ("facts", "failed_attempts", "next_hints", "open_questions", "evidence_event"):
        assert field in text
