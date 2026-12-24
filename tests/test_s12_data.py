import csv
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]
HAS_TRACES = any((PROJECT_ROOT / "logs").rglob("*.jsonl"))
HAS_KB = any((PROJECT_ROOT / "logs").rglob("kb.json"))


def _client(tmp_path, monkeypatch, settings_path=None):
    monkeypatch.setattr(
        "mini_cochise.api.ASSET_REGISTRY_PATH", tmp_path / "assets.sqlite3"
    )
    if settings_path is not None:
        monkeypatch.setattr("mini_cochise.api.UI_SETTINGS_PATH", settings_path)
    manager = SessionManager(log_dir=tmp_path / "sessions")
    return TestClient(create_app(manager))


def test_tools_registry_fields_are_backend_backed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health",
        lambda: (True, "test attacker container"),
    )
    with _client(tmp_path, monkeypatch) as client:
        tools = client.get("/api/tools").json()["tools"]
    names = {tool["name"] for tool in tools}
    assert names == {"run_shell", "read_file", "http_request", "submit_proof"}
    for tool in tools:
        assert isinstance(tool["enabled"], bool)
        assert tool["enabled"] is True
        assert "timeout_s" in tool
        assert tool["health"] == "ready"
        assert tool["source"].startswith("builtin:")
    by_name = {tool["name"]: tool for tool in tools}
    assert by_name["run_shell"]["timeout_s"] == 60.0
    assert by_name["http_request"]["timeout_s"] == 60.0
    assert by_name["submit_proof"]["timeout_s"] is None


def test_assets_have_scope_technology_and_evidence(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        assets = client.get("/api/assets").json()["assets"]
    by_id = {asset["asset_id"]: asset for asset in assets}
    web = by_id["asset-web-192.168.132.11-8080"]
    assert "192.168.132.11:8080" in web["scope"]
    assert "DVWA" in web["technologies"]
    assert web["evidence_ids"]
    assert all(
        "#E" in evidence or ".yml#" in evidence or ".json#" in evidence
        for evidence in web["evidence_ids"]
    )

    intranet = by_id["asset-intranet-8000"]
    assert "http://intranet:8000/" in intranet["scope"]
    assert intranet["services"] == ["http", "audit-api"]
    assert intranet["evidence_ids"]

    db = by_id["asset-db-3306"]
    assert db["source"] == "lab/target.compose.yml"
    assert db["evidence_ids"] == ["lab/target.compose.yml#services.db"]

    assert "asset-192.168.132.11-8081" in by_id


@pytest.mark.skipif(not HAS_TRACES, reason="requires populated runtime trace logs")
def test_records_match_jsonl_files_and_export(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        records = client.get("/api/records").json()
        assert records["traces"]
        for trace in records["traces"]:
            path = PROJECT_ROOT / trace["jsonl_path"]
            assert path.is_file()
            assert trace["event_count"] > 0
            assert trace["id"]

        exported = client.get("/api/records/export")
        assert exported.status_code == 200
        assert "attachment" in exported.headers["content-disposition"]
        assert "traces" in exported.json()

        # A real trace is replayable as text.
        run_id = records["traces"][0]["id"]
        replay = client.get(f"/api/replay/{run_id}")
        assert replay.status_code == 200
        assert "stop_reason" in replay.text


@pytest.mark.skipif(not HAS_TRACES, reason="requires populated runtime trace logs")
def test_failures_are_log_derived_and_replayable(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        failures = client.get("/api/failures").json()["failures"]
    assert failures
    for failure in failures[:5]:
        assert failure["run_id"]
        assert failure["task_id"]
        assert failure["failure_type"]
        assert failure["reason"]
        assert failure["retry_suggestion"]
        assert failure["replay_url"].endswith(failure["run_id"])
        assert (PROJECT_ROOT / failure["log_file"]).is_file()
    first = failures[0]
    with _client(tmp_path / "replay", monkeypatch) as client:
        replay = client.get(first["replay_url"])
    assert replay.status_code == 200
    assert "stop_reason" in replay.text


@pytest.mark.skipif(not HAS_KB, reason="requires populated runtime KB logs")
def test_knowledge_is_from_kb_files_searchable_and_redacted(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        payload = client.get("/api/knowledge").json()
        assert payload["total"] >= 1
        assert payload["notes"]
        for note in payload["notes"][:10]:
            assert note["source"].endswith(".json") or ".json#" in note["source"]
            assert note["evidence_event"].startswith("E")
            assert note["fact_id"]
            assert note["tags"]
            assert not re.search(
                r"\b(?:cmd|lfi|upl|audit|proof_db)_[0-9a-f]{8,}\b",
                note["value"],
                re.I,
            )

        sample = payload["notes"][0]
        matched = client.get(
            "/api/knowledge", params={"q": sample["evidence_event"]}
        ).json()
        assert matched["notes"]
        assert any(
            note["evidence_event"] == sample["evidence_event"]
            for note in matched["notes"]
        )


def test_settings_do_not_expose_key_and_persist_preferences(
    tmp_path, monkeypatch
):
    settings_file = tmp_path / "ui_settings.json"
    with _client(tmp_path, monkeypatch, settings_path=settings_file) as client:
        settings = client.get("/api/settings").json()
        assert isinstance(settings["api_key_configured"], bool)
        assert "api_key" not in settings
        assert "LITELLM_API_KEY" not in json.dumps(settings)
        assert "max_total_steps" in settings["budgets"]
        assert "max_run_tokens" in settings["budgets"]
        assert settings["cache_enabled"] is True
        assert settings["theme"] == "obsidian"

        updated = client.put(
            "/api/settings", json={"cache_enabled": False, "theme": "amber"}
        )
        assert updated.status_code == 200
        assert updated.json()["cache_enabled"] is False
        assert updated.json()["theme"] == "amber"

        reloaded = client.get("/api/settings").json()
        assert reloaded["cache_enabled"] is False
        assert reloaded["theme"] == "amber"
        on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
        assert on_disk == {"cache_enabled": False, "theme": "amber"}

        for theme in ("mono-light", "mono-dark", "amber"):
            themed = client.put("/api/settings", json={"theme": theme})
            assert themed.status_code == 200, themed.text
            assert themed.json()["theme"] == theme
            assert client.get("/api/settings").json()["theme"] == theme
        rejected = client.put("/api/settings", json={"theme": "neon"})
        assert rejected.status_code == 422
