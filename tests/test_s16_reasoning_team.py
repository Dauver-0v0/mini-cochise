"""0.6.0 reasoning_effort propagation and agent team consultation."""

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from mini_cochise.api import SessionManager, _custom_task_from_request, create_app
from mini_cochise.api import CreateSessionRequest
from mini_cochise.controller import run_task
from mini_cochise.executor import Executor
from mini_cochise.kb import KnowledgeBase
from mini_cochise.llm_client import LLMClient, LLMClientError, LLMConfig
from mini_cochise.logger import EventLogger
from mini_cochise.models import PlannerTaskSpec, ToolResult
from mini_cochise.planner import Planner
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import load_task
from mini_cochise.team import TEAM_ROLES, run_team_consultation
from mini_cochise.tool_onboarding import GitHubToolService

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


class FakeTools:
    def __init__(self):
        self.available_tools = ["run_shell", "read_file", "http_request", "submit_proof"]
        self.workspace_root = "/workspace"
        self.calls = []

    def external_capabilities(self):
        return []

    def http_request(self, method, url, timeout_s=10):
        return ToolResult(
            tool="http_request",
            ok=True,
            output={
                "status_code": 200,
                "headers": {"server": "Fake/1.0"},
                "body": "",
                "url": url,
                "truncated": False,
            },
        )

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "read_file":
            return ToolResult(
                tool="read_file",
                ok=True,
                output={"path": args.get("path"), "content": "abc", "total_chars": 3},
            )
        return ToolResult(tool=tool, ok=False, error="not expected")


def _resp(text, prompt_tokens=5, completion_tokens=3):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _live_client(completion_fn):
    config = LLMConfig(
        planner_model="env/planner",
        executor_model="env/executor",
        compressor_model="env/compressor",
        api_key=SecretStr("test-key-1234"),
    )
    return LLMClient(config=config, mock=False, completion_fn=completion_fn)


def _wait_terminal(client, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _setup(tmp_path, completion=None, tools_factory=None, llm_client_factory=None):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=tools_factory,
        llm_client_factory=llm_client_factory,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def test_llm_client_reasoning_effort_param_and_rejection_fallback():
    calls = []

    def completion(**kwargs):
        calls.append(dict(kwargs))
        return _resp("ok")

    client = _live_client(completion)
    assert client.reasoning_effort == "auto"
    client.complete("planner", [{"role": "user", "content": "hi"}])
    assert "reasoning_effort" not in calls[-1]

    client.reasoning_effort = "high"
    client.complete("planner", [{"role": "user", "content": "hi"}])
    assert calls[-1]["reasoning_effort"] == "high"

    client.reasoning_effort = "not-a-level"
    assert client.reasoning_effort == "auto"

    # Provider rejects the parameter: fall back once without it.
    attempts = []

    def rejecting(**kwargs):
        attempts.append(dict(kwargs))
        if "reasoning_effort" in kwargs:
            raise RuntimeError("Unsupported parameter: 'reasoning_effort'")
        return _resp("fallback ok")

    rejecting_client = _live_client(rejecting)
    rejecting_client.reasoning_effort = "medium"
    response = rejecting_client.complete(
        "planner", [{"role": "user", "content": "hi"}]
    )
    assert response.text == "fallback ok"
    assert len(attempts) == 2
    assert attempts[0]["reasoning_effort"] == "medium"
    assert "reasoning_effort" not in attempts[1]
    assert len(rejecting_client.calls) == 1

    # Fallback only once: a second failure surfaces as LLMClientError.
    always = []

    def always_reject(**kwargs):
        always.append(dict(kwargs))
        raise RuntimeError("unknown field reasoning_effort")

    always_client = _live_client(always_reject)
    always_client.reasoning_effort = "low"
    with pytest.raises(LLMClientError):
        always_client.complete("planner", [{"role": "user", "content": "hi"}])
    assert len(always) == 2

    # Unrelated errors do not trigger a reasoning_effort fallback; secrets redacted.
    unrelated = []

    def unauthorized(**kwargs):
        unrelated.append(dict(kwargs))
        raise RuntimeError("401 bad key test-key-1234")

    unauth_client = _live_client(unauthorized)
    unauth_client.reasoning_effort = "high"
    with pytest.raises(LLMClientError) as excinfo:
        unauth_client.complete("planner", [{"role": "user", "content": "hi"}])
    assert len(unrelated) == 1
    assert "test-key-1234" not in str(excinfo.value)
    assert "[REDACTED]" in str(excinfo.value)


def test_planner_and_executor_context_and_requests_carry_reasoning_effort(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    captured = []
    spec_json = json.dumps(
        {
            "goal": "read the material",
            "hypothesis": "base64 decodes to proof",
            "allowed_tools": ["read_file", "submit_proof"],
            "max_executor_steps": 1,
            "success_criteria": "proof submitted",
        }
    )
    tool_call_json = json.dumps({"tool": "read_file", "args": {"path": "encoded.txt"}})

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        captured.append(kwargs)
        if "Mini Cochise Planner" in system:
            return _resp(spec_json)
        if "Mini Cochise Executor" in system:
            return _resp(tool_call_json)
        raise RuntimeError("unexpected role")

    client = _live_client(completion)
    client.reasoning_effort = "high"

    planner = Planner(client)
    result = planner.plan(task)
    assert result.status == "ok", result.error
    planner_call = captured[-1]
    assert planner_call["reasoning_effort"] == "high"
    planner_context = json.loads(
        planner_call["messages"][-1]["content"].split("Context:\n", 1)[1]
    )
    assert planner_context["reasoning_effort"] == "high"

    spec = PlannerTaskSpec.model_validate(json.loads(spec_json))
    logger = EventLogger(tmp_path / "exec.jsonl", "run-exec", task.id)
    kb = KnowledgeBase(run_id="run-exec", task_id=task.id)
    executor = Executor(
        client=client,
        tools=FakeTools(),
        task=task,
        kb=kb,
        logger=logger,
    )
    messages = executor._live_messages(spec, [], step=1, max_steps=1)
    executor_context = json.loads(
        messages[-1]["content"].split("Context:\n", 1)[1]
    )
    assert executor_context["reasoning_effort"] == "high"
    executor.execute(spec, max_steps=1)
    executor_call = captured[-1]
    assert executor_call["reasoning_effort"] == "high"
    executor_prompt_context = json.loads(
        executor_call["messages"][-1]["content"].split("Context:\n", 1)[1]
    )
    assert executor_prompt_context["reasoning_effort"] == "high"

    # auto omits the parameter entirely
    captured.clear()
    client.reasoning_effort = "auto"
    planner.plan(task)
    assert "reasoning_effort" not in captured[-1]


def _team_completion(captured, planner_prompts, barrier=None, failures=None):
    failures = failures or {}
    roles = TEAM_ROLES

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise 智能体团队" in system:
            role = next(r for r in roles if f"专家成员 {r}" in system)
            captured.append(("team", role, kwargs))
            if barrier is not None:
                barrier.wait(timeout=5)
            if role in failures:
                raise RuntimeError(failures[role])
            return _resp(
                json.dumps(
                    {
                        "assessment": f"{role} assessment: target is reachable",
                        "findings": [f"{role} finding A", f"{role} shared finding"],
                        "recommended_actions": [
                            f"{role} action A",
                            f"{role} shared action",
                        ],
                        "evidence_gaps": [f"{role} gap A", f"{role} shared gap"],
                    }
                )
            )
        if "Mini Cochise Planner" in system:
            captured.append(("planner", kwargs))
            planner_prompts.append(user)
            return _resp(
                json.dumps(
                    {
                        "goal": "consolidate team briefing",
                        "hypothesis": "team findings guide next probe",
                        "allowed_tools": ["finish_task"],
                        "max_executor_steps": 1,
                        "success_criteria": "summary emitted",
                    }
                )
            )
        if "Mini Cochise Executor" in system:
            captured.append(("executor", kwargs))
            return _resp(
                json.dumps(
                    {"tool": "finish_task", "args": {"summary": "团队会诊后完成。"}}
                )
            )
        raise RuntimeError("skip compressor")

    return completion


def test_team_consultation_runs_parallel_before_planner_with_events_context_and_budget(
    tmp_path,
):
    captured = []
    planner_prompts = []
    barrier = threading.Barrier(len(TEAM_ROLES))
    manager, client = _setup(
        tmp_path,
        _team_completion(captured, planner_prompts, barrier=barrier),
    )
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "检查目标首页服务。",
                "recon": False,
                "max_steps": 4,
                "team_enabled": True,
                "reasoning_effort": "high",
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        state = manager.get(sid)
        # Reports/graphs tolerate the new team_* events.
        report_response = client.get(f"/api/sessions/{sid}/report")
        assert report_response.status_code == 200
        graph_response = client.get(f"/api/sessions/{sid}/graph")
        assert graph_response.status_code == 200

        events = final["events"]
        names = [event["event"] for event in events]
        planner_index = names.index("planner")
        assert names[0] == "run_start"
        assert names.index("team_start") < names.index("team_synthesis") < planner_index
        team_results = [e for e in events if e["event"] == "team_result"]
        assert len(team_results) == 3
        assert all(e["agent"] == "team" for e in team_results)
        assert {e["tool"] for e in team_results} == set(TEAM_ROLES)
        for event in team_results:
            payload = json.loads(event["result_summary"])
            assert set(payload) >= {
                "role",
                "assessment",
                "findings",
                "recommended_actions",
                "evidence_gaps",
            }
            assert payload["role"] == event["tool"]
            assert event["prompt_tokens"] == 5
            assert event["completion_tokens"] == 3
        assert all(
            names.index("team_start") < index < names.index("team_synthesis")
            for index, name in enumerate(names)
            if name == "team_result"
        )
        team_start = next(e for e in events if e["event"] == "team_start")
        assert team_start["agent"] == "team"
        assert json.loads(team_start["result_summary"]) == {"members": list(TEAM_ROLES)}
        assert team_start["args_summary"]
        synthesis = next(e for e in events if e["event"] == "team_synthesis")
        assert synthesis["agent"] == "team"
        synthesis_payload = json.loads(synthesis["result_summary"])
        assert synthesis_payload["failed_members"] == []
        for role in TEAM_ROLES:
            assert f"{role} action A" in synthesis_payload["prioritized_actions"]
            assert f"{role} gap A" in synthesis_payload["evidence_gaps"]
        # Shared items are deduplicated during synthesis.
        assert synthesis_payload["prioritized_actions"].count("scout shared action") == 1
        assert synthesis_payload["evidence_gaps"].count("scout shared gap") == 1

        # Planner context includes the merged briefing and reasoning effort.
        assert planner_prompts
        planner_envelope = json.loads(
            planner_prompts[0].split("Context:\n", 1)[1]
        )
        assert planner_envelope["reasoning_effort"] == "high"
        planner_context = planner_envelope["kb_summary"]
        briefing = planner_context["team_briefing"]
        assert set(briefing["reports"]) == set(TEAM_ROLES)
        assert "scout action A" in briefing["prioritized_actions"]
        assert "pentester gap A" in briefing["evidence_gaps"]
        team_calls = [item[2] for item in captured if item[0] == "team"]
        assert len(team_calls) == 3
        for call in team_calls:
            assert call["reasoning_effort"] == "high"
            team_context = json.loads(
                call["messages"][-1]["content"].split("\n", 1)[1]
            )
            assert team_context["reasoning_effort"] == "high"
        planner_calls = [item[1] for item in captured if item[0] == "planner"]
        assert planner_calls and planner_calls[0]["reasoning_effort"] == "high"

        # Team tokens/cost are accounted in the run budget (5 calls * 8 tokens).
        assert final["total_tokens"] == 40
        assert synthesis["prompt_tokens"] == 15
        assert synthesis["completion_tokens"] == 9

        # Merged briefing is persisted in the KB as a team_briefing fact.
        kb_path = state.log_file.parent / state.log_file.stem / "kb.json"
        assert kb_path.is_file()
        kb_payload = json.loads(kb_path.read_text(encoding="utf-8"))
        team_facts = [
            fact for fact in kb_payload["facts"] if fact["type"] == "team_briefing"
        ]
        assert len(team_facts) == 1
        assert team_facts[0]["value"]["evidence_gaps"]
        assert team_facts[0]["evidence_event"].startswith("E")


def test_team_member_failure_is_recorded_and_run_continues(tmp_path):
    captured = []
    planner_prompts = []
    completion = _team_completion(
        captured,
        planner_prompts,
        failures={"scout": "scout backend exploded"},
    )

    # reviewer returns malformed JSON instead of a structured report
    original = completion

    def flaky(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise 智能体团队" in system and "专家成员 reviewer" in system:
            return _resp("this is not json")
        return original(**kwargs)

    manager, client = _setup(tmp_path, flaky)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "检查目标。",
                "recon": False,
                "max_steps": 4,
                "team_enabled": True,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        events = final["events"]
        by_tool = {
            e["tool"]: e for e in events if e["event"] == "team_result"
        }
        assert set(by_tool) == set(TEAM_ROLES)
        scout_payload = json.loads(by_tool["scout"]["result_summary"])
        assert "scout backend exploded" in scout_payload["error"]
        reviewer_payload = json.loads(by_tool["reviewer"]["result_summary"])
        assert "error" in reviewer_payload
        pentester_payload = json.loads(by_tool["pentester"]["result_summary"])
        assert pentester_payload["assessment"]
        synthesis = next(e for e in events if e["event"] == "team_synthesis")
        synthesis_payload = json.loads(synthesis["result_summary"])
        assert synthesis_payload["failed_members"] == ["reviewer", "scout"]
        assert set(synthesis_payload["errors"]) == {"scout", "reviewer"}
        assert "pentester action A" in synthesis_payload["prioritized_actions"]
        assert "pentester gap A" in synthesis_payload["evidence_gaps"]

        planner_envelope = json.loads(
            planner_prompts[0].split("Context:\n", 1)[1]
        )
        planner_context = planner_envelope["kb_summary"]
        briefing = planner_context["team_briefing"]
        assert set(briefing["reports"]) == {"pentester"}
        assert set(briefing["errors"]) == {"scout", "reviewer"}
        assert "pentester action A" in briefing["prioritized_actions"]
        # successful team call (8) + planner (8) + executor (8)
        assert final["total_tokens"] == 24


def test_team_mock_client_uses_deterministic_briefing_without_model_calls(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    task = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="检查首页。",
        ),
        service,
    )
    client = LLMClient(mock=True)

    def run_once(name):
        logger = EventLogger(tmp_path / f"{name}.jsonl", f"run-{name}", task.id)
        kb = KnowledgeBase(run_id=f"run-{name}", task_id=task.id)
        outcome = run_team_consultation(
            client=client,
            logger=logger,
            task=task,
            context={"kb_summary": {"verified_facts": []}},
            kb=kb,
        )
        return outcome, logger, kb

    outcome, logger, kb = run_once("one")
    assert client.calls == []
    assert outcome.usage.total_tokens == 0
    assert outcome.errors == {}
    assert outcome.briefing is not None
    assert set(outcome.briefing["reports"]) == set(TEAM_ROLES)
    for report in outcome.briefing["reports"].values():
        assert report["assessment"]
        assert report["recommended_actions"]
        assert report["evidence_gaps"]
    assert outcome.briefing["evidence_gaps"]
    assert [e.event for e in logger.events] == [
        "team_start",
        "team_result",
        "team_result",
        "team_result",
        "team_synthesis",
    ]
    assert all(e.agent == "team" for e in logger.events)
    assert [e.tool for e in logger.events if e.event == "team_result"] == list(
        TEAM_ROLES
    )
    facts = [fact for fact in kb.facts if fact.type == "team_briefing"]
    assert len(facts) == 1

    second, _, _ = run_once("two")
    assert second.briefing == outcome.briefing

    # Controller/run_task wiring: mock client team runs deterministically and
    # records events before the first planner round.
    tools = FakeTools()
    log_path = tmp_path / "run-mock-team.jsonl"
    report = run_task(
        task,
        RunConfig(
            max_planner_rounds=1,
            max_executor_steps=1,
            max_total_steps=1,
        ),
        client,
        tools,
        tasks_dir=tmp_path / "tasks",
        log_file=log_path,
        run_id="run-mock-team",
        team_enabled=True,
    )
    # Only the mock planner called the client; the mock team made zero calls.
    assert len(client.calls) == 1
    assert client.calls[0].model == "mock/planner"
    assert report.total_tokens == 0
    events = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    names = [item["event"] for item in events]
    assert names.index("team_start") < names.index("team_synthesis") < names.index(
        "planner"
    )
    assert names.count("team_result") == 3
    assert report.run_dir is not None
    kb_payload = json.loads(
        (Path(report.run_dir) / "kb.json").read_text(encoding="utf-8")
    )
    assert any(fact["type"] == "team_briefing" for fact in kb_payload["facts"])


def test_team_disabled_or_non_custom_does_not_emit_team_events(tmp_path):
    captured = []
    planner_prompts = []
    manager, client = _setup(
        tmp_path, _team_completion(captured, planner_prompts)
    )
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "检查目标。",
                "recon": False,
                "max_steps": 3,
                "team_enabled": False,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed"
        names = [event["event"] for event in final["events"]]
        assert "team_start" not in names
        assert "team_result" not in names
        assert "team_synthesis" not in names
        planner_envelope = json.loads(
            planner_prompts[0].split("Context:\n", 1)[1]
        )
        assert "team_briefing" not in planner_envelope["kb_summary"]
        assert planner_envelope["reasoning_effort"] == "auto"


def test_patch_reasoning_effort_during_run_updates_live_llm_client(tmp_path):
    gate = threading.Event()
    planner_started = threading.Event()
    captured = []
    clients = []

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise Planner" in system:
            captured.append(("planner", kwargs.get("reasoning_effort")))
            planner_started.set()
            assert gate.wait(5.0), "test gate was never released"
            return _resp(
                json.dumps(
                    {
                        "goal": "summarize",
                        "hypothesis": "done",
                        "allowed_tools": ["finish_task"],
                        "max_executor_steps": 1,
                        "success_criteria": "summary",
                    }
                )
            )
        if "Mini Cochise Executor" in system:
            captured.append(("executor", kwargs.get("reasoning_effort")))
            return _resp(
                json.dumps({"tool": "finish_task", "args": {"summary": "done"}})
            )
        raise RuntimeError("skip compressor")

    def factory(config):
        llm = LLMClient(config=config, mock=False, completion_fn=completion)
        clients.append(llm)
        return llm

    manager, client = _setup(tmp_path, llm_client_factory=factory)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "检查目标。",
                "recon": False,
                "max_steps": 3,
                "team_enabled": False,
                "reasoning_effort": "low",
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        assert planner_started.wait(6.0), "planner never started"
        state = manager.get(sid)
        assert state.llm_client is not None
        assert clients and state.llm_client is clients[0]
        assert clients[0].reasoning_effort == "low"

        patched = client.patch(
            f"/api/sessions/{sid}", json={"reasoning_effort": "high"}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["reasoning_effort"] == "high"
        assert clients[0].reasoning_effort == "high"

        gate.set()
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert ("planner", "low") in captured
        assert ("executor", "high") in captured
        assert manager.get(sid).llm_client is None
