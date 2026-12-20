import json
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.llm_client import LLMClient
from mini_cochise.models import ToolResult
from mini_cochise.tool_onboarding import GitHubToolService

_ENV_NAMES = (
    "LITELLM_API_KEY",
    "PLANNER_MODEL",
    "EXECUTOR_MODEL",
    "COMPRESSOR_MODEL",
    "LITELLM_BASE_URL",
    "MINI_COCHISE_MODE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


class FakeTools:
    def __init__(self):
        self.available_tools = ["run_shell", "read_file", "http_request"]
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
        return ToolResult(tool=tool, ok=False, error="not expected")


def _manager_client(tmp_path, **kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        **kwargs,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def _fake_completion(text="ok"):
    def completion(**kwargs):
        return {
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }

    return completion


def test_provider_crud_secret_storage_and_connection_test(tmp_path):
    captured = []

    def test_completion(**kwargs):
        captured.append(kwargs)
        return _fake_completion("pong")(**kwargs)

    manager, client = _manager_client(tmp_path, completion_fn=test_completion)
    key1 = "sk-secret-one-1234abcd"
    with client:
        created = client.post(
            "/api/providers",
            json={
                "name": "Provider One",
                "base_url": "https://api.example.test/v1",
                "api_key": key1,
                "models": ["model-a", "model-b"],
                "api_style": "openai",
            },
        )
        assert created.status_code == 201, created.text
        provider = created.json()
        pid = provider["id"]
        assert provider["name"] == "Provider One"
        assert provider["api_style"] == "openai"
        assert provider["api_key_set"] is True
        assert provider["api_key_hint"] == "…abcd"
        assert provider["models"] == ["model-a", "model-b"]
        assert provider["default_model"] == "model-a"
        assert key1 not in created.text
        assert key1 not in json.dumps(client.get("/api/providers").json())
        settings_payload = client.get("/api/settings").json()
        assert key1 not in json.dumps(settings_payload)
        assert any(item["id"] == pid for item in settings_payload["providers"])

        workspace = tmp_path / "workspace"
        settings_text = (workspace / "settings.json").read_text(encoding="utf-8")
        assert key1 not in settings_text
        secrets = json.loads((workspace / "secrets.json").read_text(encoding="utf-8"))
        assert secrets[pid] == key1

        # Connection test success (real code path, injected completion_fn)
        tested = client.post(f"/api/providers/{pid}/test", json={})
        assert tested.status_code == 200, tested.text
        result = tested.json()
        assert result["ok"] is True
        assert result["model"] == "model-a"
        assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
        assert result["message"]
        last = captured[-1]
        assert last["model"] == "openai/model-a"
        assert last["base_url"] == "https://api.example.test/v1"
        assert last["api_key"] == key1
        assert last["messages"] == [{"role": "user", "content": "ping"}]
        assert "password" not in json.dumps(last["messages"]).lower()

        # Model override
        tested_b = client.post(f"/api/providers/{pid}/test", json={"model": "model-b"})
        assert tested_b.status_code == 200
        assert tested_b.json()["model"] == "model-b"
        assert captured[-1]["model"] == "openai/model-b"

        # Update without api_key keeps existing secret
        updated = client.put(
            f"/api/providers/{pid}", json={"name": "Provider Renamed", "models": ["model-a", "model-c"]}
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["name"] == "Provider Renamed"
        assert body["api_key_set"] is True
        assert body["api_key_hint"] == "…abcd"
        assert body["models"] == ["model-a", "model-c"]
        assert body["default_model"] == "model-a"
        empty_key = client.put(f"/api/providers/{pid}", json={"api_key": ""})
        assert empty_key.status_code == 200
        assert json.loads((workspace / "secrets.json").read_text(encoding="utf-8"))[pid] == key1

        # Replacing key
        key2 = "sk-secret-two-9999wxyz"
        replaced = client.put(f"/api/providers/{pid}", json={"api_key": key2})
        assert replaced.status_code == 200
        assert replaced.json()["api_key_hint"] == "…wxyz"
        assert key2 not in replaced.text
        assert json.loads((workspace / "secrets.json").read_text(encoding="utf-8"))[pid] == key2

        # Connection failure returns 200 + ok:false + redacted message
        def failing(**kwargs):
            raise RuntimeError(f"401 unauthorized for key {key2}")

        manager.settings_store.completion_fn = failing
        failed = client.post(f"/api/providers/{pid}/test", json={})
        assert failed.status_code == 200
        payload = failed.json()
        assert payload["ok"] is False
        assert key2 not in json.dumps(payload)
        assert "[REDACTED]" in payload["message"] or "redacted" in payload["message"].lower()

        # Litellm style keeps model name unchanged
        manager.settings_store.completion_fn = test_completion
        litellm_provider = client.post(
            "/api/providers",
            json={
                "name": "LiteLLM",
                "base_url": "https://litellm.example.test",
                "api_key": "",
                "models": ["provider-x/model-y"],
                "api_style": "litellm",
            },
        )
        assert litellm_provider.status_code == 201
        litellm_body = litellm_provider.json()
        assert litellm_body["api_key_set"] is False
        assert litellm_body["api_key_hint"] == ""
        assert litellm_body["api_style"] == "litellm"
        tested_c = client.post(f"/api/providers/{litellm_body['id']}/test", json={})
        assert tested_c.status_code == 200
        assert tested_c.json()["ok"] is True
        assert captured[-1]["model"] == "provider-x/model-y"
        assert captured[-1]["api_key"] == "not-needed"

        # Validation errors
        assert (
            client.post(
                "/api/providers",
                json={"name": "Bad", "base_url": "ftp://x", "models": ["m"]},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/providers",
                json={"name": "Bad", "base_url": "https://x.test", "models": []},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/providers",
                json={
                    "name": "Bad",
                    "base_url": "https://x.test",
                    "models": ["m"],
                    "default_model": "missing",
                },
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/providers",
                json={
                    "name": "Bad",
                    "base_url": "https://x.test",
                    "models": ["m"],
                    "api_style": "other",
                },
            ).status_code
            in {400, 422}
        )
        assert client.put("/api/providers/prov-missing", json={"name": "x"}).status_code == 404
        assert client.post("/api/providers/prov-missing/test", json={}).status_code == 404
        assert client.delete("/api/providers/prov-missing").status_code == 404

        # Delete provider
        deleted = client.delete(f"/api/providers/{pid}")
        assert deleted.json() == {"deleted": True}
        remaining = client.get("/api/providers").json()["providers"]
        assert [item["id"] for item in remaining] == [litellm_body["id"]]
        assert pid not in json.loads((workspace / "secrets.json").read_text(encoding="utf-8"))


def test_settings_roles_budgets_persistence_and_provider_delete_cleanup(tmp_path):
    captured = []
    manager, client = _manager_client(
        tmp_path,
        completion_fn=lambda **kw: (captured.append(kw), _fake_completion("ok")(**kw))[1],
    )
    with client:
        initial = client.get("/api/settings").json()
        assert initial["default_mode"] == "mock"
        assert initial["models"] == {"planner": None, "executor": None, "compressor": None}
        assert initial["live_configured"] is False
        assert initial["api_key_configured"] is False
        assert initial["mock_available"] is True
        assert initial["providers"] == []
        assert initial["roles"] == {
            "planner": {"provider_id": None, "model": None},
            "executor": {"provider_id": None, "model": None},
            "compressor": {"provider_id": None, "model": None},
        }
        assert initial["font_scale"] == 1.0
        assert initial["approval_default"] is False
        for field in (
            "max_planner_rounds",
            "max_executor_steps",
            "max_total_steps",
            "max_run_tokens",
            "max_run_seconds",
            "compression_token_threshold",
            "compression_interval_rounds",
        ):
            assert field in initial["budgets"]

        p1 = client.post(
            "/api/providers",
            json={
                "name": "Planner Co",
                "base_url": "https://planner.example.test/v1",
                "api_key": "sk-planner-1111aaaa",
                "models": ["planner-m", "compressor-m"],
                "default_model": "planner-m",
            },
        ).json()
        p2 = client.post(
            "/api/providers",
            json={
                "name": "Executor Co",
                "base_url": "https://executor.example.test/v1",
                "api_key": "sk-executor-2222bbbb",
                "models": ["executor-m"],
            },
        ).json()

        updated = client.put(
            "/api/settings",
            json={
                "roles": {
                    "planner": {"provider_id": p1["id"], "model": "planner-m"},
                    "executor": {"provider_id": p2["id"]},
                    "compressor": {"provider_id": p1["id"], "model": "compressor-m"},
                },
                "budgets": {
                    "max_planner_rounds": 3,
                    "max_executor_steps": 4,
                    "max_total_steps": 9,
                    "max_run_seconds": 12.5,
                },
                "font_scale": 1.2,
                "default_mode": "live",
                "approval_default": True,
            },
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["roles"]["planner"] == {"provider_id": p1["id"], "model": "planner-m"}
        assert body["roles"]["executor"] == {"provider_id": p2["id"], "model": "executor-m"}
        assert body["roles"]["compressor"] == {"provider_id": p1["id"], "model": "compressor-m"}
        assert body["models"] == {
            "planner": "planner-m",
            "executor": "executor-m",
            "compressor": "compressor-m",
        }
        assert body["live_configured"] is True
        assert body["api_key_configured"] is True
        assert body["budgets"]["max_planner_rounds"] == 3
        assert body["budgets"]["max_total_steps"] == 9
        assert body["budgets"]["max_run_seconds"] == 12.5
        assert body["budgets"]["max_run_tokens"] == 120000  # default preserved
        assert body["font_scale"] == 1.2
        assert body["default_mode"] == "live"
        assert body["approval_default"] is True
        assert "sk-planner" not in json.dumps(body)
        assert "sk-executor" not in json.dumps(body)

        # invalid values
        assert client.put("/api/settings", json={"font_scale": 2.0}).status_code == 400
        assert client.put("/api/settings", json={"font_scale": 0.5}).status_code == 400
        assert client.put("/api/settings", json={"budgets": {"unknown": 1}}).status_code == 400
        assert client.put("/api/settings", json={"budgets": {"max_total_steps": -1}}).status_code == 400
        assert (
            client.put(
                "/api/settings",
                json={"roles": {"planner": {"provider_id": "prov-missing", "model": "m"}}},
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/settings",
                json={"roles": {"unknown": {"provider_id": p1["id"], "model": "m"}}},
            ).status_code
            == 400
        )

        # put approval_default / font_scale
        assert client.put("/api/settings", json={"approval_default": False}).json()["approval_default"] is False
        assert client.put("/api/settings", json={"approval_default": True}).json()["approval_default"] is True
        auto_project = client.post("/api/projects", json={"name": "Auto Approval"})
        assert auto_project.status_code == 201
        assert auto_project.json()["roe"]["require_confirmation"] is True
        explicit_project = client.post(
            "/api/projects",
            json={"name": "Explicit Off", "roe": {"require_confirmation": False}},
        )
        assert explicit_project.json()["roe"]["require_confirmation"] is False

    # reload from disk
    workspace = tmp_path / "workspace"
    stored = json.loads((workspace / "settings.json").read_text(encoding="utf-8"))
    assert stored["font_scale"] == 1.2
    assert stored["budgets"]["max_total_steps"] == 9
    assert stored["approval_default"] is True
    assert stored["default_mode"] == "live"
    assert "sk-planner-1111aaaa" not in json.dumps(stored)

    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    client2 = TestClient(create_app(reloaded))
    with client2:
        again = client2.get("/api/settings").json()
        assert again["font_scale"] == 1.2
        assert again["budgets"]["max_total_steps"] == 9
        assert again["roles"]["planner"]["provider_id"] == p1["id"]
        assert again["live_configured"] is True
        assert again["default_mode"] == "live"
        assert again["approval_default"] is True

        # deleting a referenced provider clears role assignments
        assert client2.delete(f"/api/providers/{p1['id']}").json() == {"deleted": True}
        after = client2.get("/api/settings").json()
        assert after["roles"]["planner"] == {"provider_id": None, "model": None}
        assert after["roles"]["compressor"] == {"provider_id": None, "model": None}
        assert after["roles"]["executor"]["provider_id"] == p2["id"]
        assert after["models"]["planner"] is None
        assert after["models"]["executor"] == "executor-m"
        assert "compressor" not in json.dumps(after["roles"]) or after["roles"]["compressor"]["provider_id"] is None
        secrets = json.loads((workspace / "secrets.json").read_text(encoding="utf-8"))
        assert p1["id"] not in secrets


def test_settings_fallback_to_env_when_no_saved_config(tmp_path, monkeypatch):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    client = TestClient(create_app(manager))
    with client:
        no_env = client.get("/api/settings").json()
        assert no_env["live_configured"] is False
        assert no_env["api_key_configured"] is False
        assert no_env["models"]["planner"] is None

        monkeypatch.setenv("PLANNER_MODEL", "env/planner-m")
        monkeypatch.setenv("EXECUTOR_MODEL", "env/executor-m")
        monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor-m")
        monkeypatch.setenv("LITELLM_API_KEY", "env-secret-key-0000")
        with_env = client.get("/api/settings").json()
        assert with_env["models"] == {
            "planner": "env/planner-m",
            "executor": "env/executor-m",
            "compressor": "env/compressor-m",
        }
        assert with_env["live_configured"] is True
        assert with_env["api_key_configured"] is True
        assert "env-secret-key-0000" not in json.dumps(with_env)

        monkeypatch.setenv("MINI_COCHISE_MODE", "live")
        assert client.get("/api/settings").json()["default_mode"] == "live"
        # explicit saved default_mode overrides env
        client.put("/api/settings", json={"default_mode": "mock"})
        assert client.get("/api/settings").json()["default_mode"] == "mock"


def test_live_session_uses_per_role_provider_settings(tmp_path):
    captured = []

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        captured.append(
            {
                "system": system,
                "model": kwargs["model"],
                "api_key": kwargs["api_key"],
                "base_url": kwargs.get("base_url"),
            }
        )
        if "Mini Cochise Planner" in system:
            text = json.dumps(
                {
                    "goal": "finish",
                    "hypothesis": "done",
                    "allowed_tools": ["finish_task"],
                    "max_executor_steps": 1,
                    "success_criteria": "summary",
                }
            )
        elif "Mini Cochise Executor" in system:
            text = json.dumps({"tool": "finish_task", "args": {"summary": "done"}})
        else:
            raise RuntimeError("skip compressor")
        return _fake_completion(text)(**kwargs)

    tools = FakeTools()
    manager, client = _manager_client(
        tmp_path, completion_fn=completion, tools_factory=lambda task: tools
    )
    with client:
        p1 = client.post(
            "/api/providers",
            json={
                "name": "PlannerCo",
                "base_url": "https://planner.example.test/v1",
                "api_key": "sk-planner-key-1111",
                "models": ["planner-m"],
            },
        ).json()
        p2 = client.post(
            "/api/providers",
            json={
                "name": "ExecutorCo",
                "base_url": "https://executor.example.test/v1",
                "api_key": "sk-executor-key-2222",
                "models": ["executor-m"],
            },
        ).json()
        roles = client.put(
            "/api/settings",
            json={
                "roles": {
                    "planner": {"provider_id": p1["id"], "model": "planner-m"},
                    "executor": {"provider_id": p2["id"], "model": "executor-m"},
                    "compressor": {"provider_id": p1["id"], "model": "planner-m"},
                }
            },
        ).json()
        assert roles["live_configured"] is True

        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Check the landing page.",
                "recon": False,
                "max_steps": 3,
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            snap = client.get(f"/api/sessions/{session_id}").json()
            if snap["status"] in {"completed", "failed", "stopped"}:
                break
            time.sleep(0.05)
        assert snap["status"] == "completed", snap
        assert snap["stop_reason"] == "agent_finished"

        planner_calls = [c for c in captured if "Mini Cochise Planner" in c["system"]]
        executor_calls = [c for c in captured if "Mini Cochise Executor" in c["system"]]
        compressor_calls = [c for c in captured if "Mini Cochise Planner" not in c["system"] and "Mini Cochise Executor" not in c["system"]]
        assert planner_calls
        assert planner_calls[0]["model"] == "openai/planner-m"
        assert planner_calls[0]["base_url"] == "https://planner.example.test/v1"
        assert planner_calls[0]["api_key"] == "sk-planner-key-1111"
        assert executor_calls
        assert executor_calls[0]["model"] == "openai/executor-m"
        assert executor_calls[0]["base_url"] == "https://executor.example.test/v1"
        assert executor_calls[0]["api_key"] == "sk-executor-key-2222"
        for call in compressor_calls:
            assert call["base_url"] == "https://planner.example.test/v1"
            assert call["api_key"] == "sk-planner-key-1111"
        # no secrets leak in session snapshot / events
        snapshot_text = json.dumps(client.get(f"/api/sessions/{session_id}").json())
        for secret in ("sk-planner-key-1111", "sk-executor-key-2222"):
            assert secret not in snapshot_text

        # Direct LLMConfig role resolution stays consistent
        direct = []
        llm_client = LLMClient(
            config=manager.settings_store.llm_config(),
            mock=False,
            completion_fn=lambda **kw: (direct.append(kw), _fake_completion("ok")(**kw))[1],
        )
        llm_client.complete("planner", [{"role": "user", "content": "hi"}])
        llm_client.complete("executor", [{"role": "user", "content": "hi"}])
        assert direct[0]["model"] == "openai/planner-m"
        assert direct[0]["base_url"] == "https://planner.example.test/v1"
        assert direct[1]["model"] == "openai/executor-m"
        assert direct[1]["base_url"] == "https://executor.example.test/v1"
        assert direct[1]["api_key"] == "sk-executor-key-2222"
