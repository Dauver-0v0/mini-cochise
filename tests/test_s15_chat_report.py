import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.models import ToolResult
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


class FakeTools:
    def __init__(self, *, body="ok", headers=None, status_code=200):
        self.available_tools = ["run_shell", "read_file", "http_request"]
        self.workspace_root = "/workspace"
        self.calls = []
        self.http_requests = []
        self.body = body
        self.headers = headers or {"server": "FakeServer/1.0", "x-powered-by": "PHP/8.1"}
        self.status_code = status_code

    def external_capabilities(self):
        return []

    def http_request(self, method, url, timeout_s=10):
        self.http_requests.append((method, url))
        return ToolResult(
            tool="http_request",
            ok=True,
            output={
                "status_code": self.status_code,
                "headers": dict(self.headers),
                "body": self.body,
                "url": url,
                "truncated": False,
            },
        )

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "http_request":
            return self.http_request(
                args.get("method", "GET"), args.get("url", ""), args.get("timeout_s", 10)
            )
        if tool == "run_shell":
            return ToolResult(
                tool="run_shell",
                ok=True,
                output={"exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False},
            )
        if tool == "read_file":
            return ToolResult(tool="read_file", ok=True, output={"path": args.get("path")})
        return ToolResult(tool=tool, ok=False, error="unknown tool")


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _planner_spec(tools, goal="goal", steps=1):
    return json.dumps(
        {
            "goal": goal,
            "hypothesis": "evidence driven",
            "allowed_tools": tools,
            "max_executor_steps": steps,
            "success_criteria": "observation recorded",
        }
    )


def _wait_terminal(client, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _setup(tmp_path, completion, tools=None):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=(lambda task: tools) if tools is not None else None,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def test_running_message_queued_operator_event_and_planner_context(tmp_path):
    gate = threading.Event()
    executor_started = threading.Event()
    planner_prompts = []
    state = {"planner": 0, "executor": 0}

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise Planner" in system:
            state["planner"] += 1
            planner_prompts.append(user)
            if state["planner"] == 1:
                return _resp(_planner_spec(["http_request"], "probe homepage"))
            return _resp(_planner_spec(["finish_task"], "summarize"))
        if "Mini Cochise Executor" in system:
            state["executor"] += 1
            if state["executor"] == 1:
                executor_started.set()
                assert gate.wait(5.0), "test gate was never released"
                return _resp(
                    json.dumps(
                        {
                            "tool": "http_request",
                            "args": {"method": "GET", "url": "http://127.0.0.1:18080/"},
                        }
                    )
                )
            return _resp(
                json.dumps(
                    {"tool": "finish_task", "args": {"summary": "首页返回 200，已记录证据。"}}
                )
            )
        raise RuntimeError("skip compressor")

    tools = FakeTools()
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Probe the homepage.",
                "recon": False,
                "max_steps": 6,
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        assert executor_started.wait(6.0), "executor never started"

        queued = client.post(
            f"/api/sessions/{session_id}/message",
            json={"content": "也检查 /admin 路径"},
        )
        assert queued.status_code == 200, queued.text
        queued_body = queued.json()
        assert queued_body["queued"] is True
        assert queued_body["follow_up"] is False
        assert queued_body["message"]["role"] == "user"
        assert queued_body["message"]["content"] == "也检查 /admin 路径"
        assert queued_body["session"]["id"] == session_id
        assert queued_body["session"]["status"] in {"running", "stopping"}
        assert any(
            item["content"] == "也检查 /admin 路径"
            for item in queued_body["session"]["messages"]
        )

        mid = client.get(f"/api/sessions/{session_id}").json()
        mid_events = [event["event"] for event in mid["events"]]
        assert "operator_message" in mid_events
        op_event = next(
            event for event in mid["events"] if event["event"] == "operator_message"
        )
        assert "也检查 /admin 路径" in op_event["result_summary"]

        gate.set()
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        assert final["success"] is False

        assert len(planner_prompts) >= 2
        assert "也检查 /admin 路径" in planner_prompts[1]
        assert "operator_messages" in planner_prompts[1]

        events = final["events"]
        names = [event["event"] for event in events]
        assert names[0] == "run_start"
        assert names[-1] == "run_end"
        assert "operator_message" in names
        assert "assistant_message" in names
        assert names.index("assistant_message") < names.index("run_end")
        final_messages = final["messages"]
        assert final_messages[-1]["role"] == "assistant"
        assert final_messages[-1]["kind"] == "final"
        assert final_messages[-1]["content"].strip()
        assert any(
            message["role"] == "user" and message["content"] == "也检查 /admin 路径"
            for message in final_messages
        )
        assert final["report_available"] is True

        # SSE includes operator / assistant events for the completed session
        sse = client.get(f"/api/sessions/{session_id}/events")
        assert sse.status_code == 200
        assert '"event": "operator_message"' in sse.text
        assert '"event": "assistant_message"' in sse.text
        assert '"event": "run_end"' in sse.text
        assert client.post("/api/sessions/missing/message", json={"content": "x"}).status_code == 404
    with TestClient(create_app(manager)) as client2:
        assert client2.post("/api/sessions/missing/message", json={"content": "x"}).status_code == 404


def test_terminal_message_creates_follow_up_session_with_chat_history(tmp_path):
    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise Planner" in system:
            return _resp(
                json.dumps(
                    {
                        "goal": "check",
                        "hypothesis": "check",
                        "allowed_tools": ["finish_task"],
                        "max_executor_steps": 1,
                        "success_criteria": "summary",
                    }
                )
            )
        if "Mini Cochise Executor" in system:
            return _resp(json.dumps({"tool": "finish_task", "args": {"summary": "follow-up done"}}))
        raise RuntimeError("skip compressor")

    manager, client = _setup(tmp_path, completion, FakeTools())
    with client:
        project = client.post("/api/projects", json={"name": "Chat Project"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        ).json()
        old_id = created["id"]
        old_final = _wait_terminal(client, old_id)
        assert old_final["messages"][-1]["kind"] == "final"

        empty = client.post(f"/api/sessions/{old_id}/message", json={"content": "   "})
        assert empty.status_code == 400

        follow = client.post(
            f"/api/sessions/{old_id}/message", json={"content": "继续检查 /admin"}
        )
        assert follow.status_code == 200, follow.text
        body = follow.json()
        assert body["queued"] is False
        assert body["follow_up"] is True
        new_session = body["session"]
        new_id = new_session["id"]
        assert new_id != old_id
        assert new_session["parent_session_id"] == old_id
        assert new_session["project_id"] == pid
        assert new_session["mode"] == "mock"
        # inherited chat history + the new user message
        contents = [(m["role"], m["content"]) for m in new_session["messages"]]
        assert ("assistant", old_final["messages"][-1]["content"]) in contents or any(
            m["role"] == "assistant" and m["kind"] == "final"
            for m in new_session["messages"]
        )
        assert ("user", "继续检查 /admin") in contents

        new_final = _wait_terminal(client, new_id)
        assert new_final["status"] == "completed"
        assert new_final["parent_session_id"] == old_id
        assert any(
            m["role"] == "user" and m["content"] == "继续检查 /admin"
            for m in new_final["messages"]
        )
        assert new_final["messages"][-1]["kind"] == "final"

        sessions = client.get(f"/api/projects/{pid}/sessions").json()["sessions"]
        assert {item["id"] for item in sessions} == {old_id, new_id}

        # SSE for the new session replays stored events
        sse = client.get(f"/api/sessions/{new_id}/events")
        assert sse.status_code == 200
        assert '"event": "run_start"' in sse.text
        assert '"event": "run_end"' in sse.text


def test_report_markdown_review_redaction_and_ask(tmp_path, monkeypatch):
    planner_prompts = []
    state = {"planner": 0, "executor": 0}
    body_text = (
        "login page password=hunter2secret "
        "token=cmd_deadbeef1234 Authorization: Bearer abcdefghijklmnop"
    )

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise Planner" in system:
            state["planner"] += 1
            planner_prompts.append(user)
            if state["planner"] == 1:
                return _resp(_planner_spec(["http_request"], "HTTP 探测首页"))
            return _resp(_planner_spec(["finish_task"], "汇总报告"))
        if "Mini Cochise Executor" in system:
            state["executor"] += 1
            if state["executor"] == 1:
                return _resp(
                    json.dumps(
                        {
                            "tool": "http_request",
                            "args": {"method": "GET", "url": "http://127.0.0.1:18080/"},
                        }
                    )
                )
            return _resp(
                json.dumps(
                    {
                        "tool": "finish_task",
                        "args": {
                            "summary": "目标首页返回 200，Server FakeServer/1.0；token=supersecrettoken123"
                        },
                    }
                )
            )
        raise RuntimeError("skip compressor")

    tools = FakeTools(body=body_text)
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Inspect the login page.",
                "max_steps": 6,
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        assert final["report_available"] is True
        assert tools.http_requests, "recon should have probed the target"
        assert tools.calls, "agent HTTP probe should have run"

        report_resp = client.get(f"/api/sessions/{session_id}/report")
        assert report_resp.status_code == 200, report_resp.text
        report = report_resp.json()
        for key in (
            "session_id",
            "project_id",
            "title",
            "generated_at",
            "markdown",
            "stats",
            "findings",
        ):
            assert key in report
        assert report["session_id"] == session_id
        stats = report["stats"]
        for key in ("steps", "tool_calls", "events", "assets", "findings", "tokens", "duration_s"):
            assert key in stats
        assert stats["tool_calls"] >= 2
        assert stats["events"] >= 6
        assert stats["assets"] >= 1
        assert stats["findings"] >= 1
        assert isinstance(stats["tokens"], int)
        assert isinstance(stats["duration_s"], (int, float))
        assert report["findings"]
        markdown = report["markdown"]
        for heading in (
            "## 1. 目标与范围",
            "## 2. 执行摘要",
            "## 3. 攻击链",
            "## 4. 人工复现步骤",
            "## 5. 工具与命令时间线",
            "## 6. 资产与端点",
            "## 7. 发现与证据引用",
            "## 8. Operator 消息",
            "## 9. 限制与人工复核",
        ):
            assert heading in markdown, heading
        assert isinstance(report.get("attack_chain"), list)
        assert isinstance(report.get("reproduction_steps"), list)
        assert report["attack_chain"], "successful observed operations should form an attack chain"
        assert report["reproduction_steps"]
        assert "http://127.0.0.1:18080" in markdown
        assert "#E" in markdown
        assert "确定性侦察" in markdown or "HTTP 探测" in markdown
        assert "Operator" in markdown
        # secrets redacted everywhere
        serialized = json.dumps(report, ensure_ascii=False)
        for secret in (
            "hunter2secret",
            "cmd_deadbeef1234",
            "abcdefghijklmnop",
            "supersecrettoken123",
        ):
            assert secret not in serialized, secret
        assert "redacted" in markdown.lower()

        reports_dir = tmp_path / "workspace" / "reports"
        saved_json = reports_dir / f"{session_id}.json"
        saved_md = reports_dir / f"{session_id}.md"
        assert saved_json.is_file() and saved_md.is_file()
        assert saved_md.read_text(encoding="utf-8") == markdown

        md_resp = client.get(f"/api/sessions/{session_id}/report.md")
        assert md_resp.status_code == 200
        assert md_resp.headers["content-type"].startswith("text/markdown")
        assert "charset=utf-8" in md_resp.headers["content-type"].lower()
        assert "attachment" in md_resp.headers["content-disposition"].lower()
        assert "# Mini Cochise 报告" in md_resp.text
        assert saved_md.read_text(encoding="utf-8") == md_resp.text
        for secret in ("hunter2secret", "cmd_deadbeef1234", "supersecrettoken123"):
            assert secret not in md_resp.text

        # Review persisted, redacted and included in the report
        reviewed = client.put(
            f"/api/sessions/{session_id}/review",
            json={
                "status": "confirmed",
                "notes": "人工复核通过 password=hunter2secret",
                "tags": ["reviewed", "web", "reviewed"],
            },
        )
        assert reviewed.status_code == 200, reviewed.text
        review = reviewed.json()["review"]
        assert review["status"] == "confirmed"
        assert review["tags"] == ["reviewed", "web"]
        assert "hunter2secret" not in review["notes"]
        assert "<redacted>" in review["notes"]
        assert review["updated_at"]
        assert client.get(f"/api/sessions/{session_id}").json()["review"] == review
        refreshed = client.get(f"/api/sessions/{session_id}/report").json()
        assert "confirmed" in refreshed["markdown"]
        assert "人工复核通过" in refreshed["markdown"]
        assert "hunter2secret" not in refreshed["markdown"]

        # Deterministic ask without any model configuration
        for name in (
            "PLANNER_MODEL",
            "EXECUTOR_MODEL",
            "COMPRESSOR_MODEL",
            "LITELLM_API_KEY",
        ):
            monkeypatch.delenv(name, raising=False)
        deterministic = client.post(
            f"/api/sessions/{session_id}/ask",
            json={"question": "首页返回的状态码是什么？"},
        )
        assert deterministic.status_code == 200, deterministic.text
        det = deterministic.json()
        assert det["used_model"] is False
        assert det["answer"].strip()
        assert "200" in det["answer"]
        assert client.post(
            f"/api/sessions/{session_id}/ask", json={"question": "   "}
        ).status_code == 400

        # Ask with injected model completion
        monkeypatch.setenv("PLANNER_MODEL", "env/planner")
        monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
        ask_calls = []

        def ask_completion(**kwargs):
            ask_calls.append(kwargs)
            return _resp("根据报告 #E3，目标首页返回 HTTP 200。")

        manager.ask_completion_fn = ask_completion
        modeled = client.post(
            f"/api/sessions/{session_id}/ask",
            json={"question": "首页返回什么？"},
        )
        assert modeled.status_code == 200, modeled.text
        modeled_body = modeled.json()
        assert modeled_body["used_model"] is True
        assert modeled_body["model"] == "env/planner"
        assert "#E3" in modeled_body["answer"]
        assert ask_calls
        assert "只读评审助手" in ask_calls[0]["messages"][0]["content"]
        assert "首页返回什么？" in ask_calls[0]["messages"][-1]["content"]
        assert "# Mini Cochise 报告" in ask_calls[0]["messages"][-1]["content"]

        # Ask falls back deterministically when the model call fails
        def failing_ask(**kwargs):
            raise RuntimeError("provider down")

        manager.ask_completion_fn = failing_ask
        fallback = client.post(
            f"/api/sessions/{session_id}/ask",
            json={"question": "发现有哪些？"},
        )
        assert fallback.status_code == 200
        assert fallback.json()["used_model"] is False
        assert fallback.json()["answer"].strip()

        # 404s
        assert client.get("/api/sessions/missing/report").status_code == 404
        assert client.get("/api/sessions/missing/report.md").status_code == 404
        assert client.put("/api/sessions/missing/review", json={"status": "confirmed"}).status_code == 404
        assert client.post("/api/sessions/missing/ask", json={"question": "x"}).status_code == 404
        assert client.get("/api/sessions/missing/approvals").status_code == 404
        assert client.get("/api/sessions/missing/graph").status_code == 404

    # Review + report survive a restart (reloaded from workspace metadata + JSONL)
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    with TestClient(create_app(reloaded)) as client2:
        loaded = client2.get(f"/api/sessions/{session_id}").json()
        assert loaded["review"]["status"] == "confirmed"
        assert loaded["review"]["tags"] == ["reviewed", "web"]
        reloaded_report = client2.get(f"/api/sessions/{session_id}/report").json()
        assert "confirmed" in reloaded_report["markdown"]
        assert reloaded_report["stats"]["tool_calls"] >= 2
