"""Multi-host control terminal: host registry, remote HTTP shell, file manager."""

import base64
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise import control_center
from mini_cochise.api import SessionManager, create_app
from mini_cochise.models import ToolResult
from mini_cochise.tool_onboarding import GitHubToolService


class FakeTools:
    def __init__(self):
        self.calls = []

    def call(self, tool, args):
        self.calls.append((tool, dict(args or {})))
        return ToolResult(
            tool="run_shell",
            ok=True,
            output={"exit_code": 0, "stdout": "attacker-ok\n", "stderr": "", "truncated": False},
        )


def _offline(**_kwargs):
    raise RuntimeError("offline test model")


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(control_center, "ATTACKER_WORKSPACE", tmp_path / "attacker_ws")


def _setup(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    tools = FakeTools()
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=_offline,
        tools_factory=lambda task: tools,
    )
    return manager, tools, TestClient(create_app(manager, tool_service=service))


def _session(client, permission="full", scope=None):
    scope = scope or ["192.168.132.11:8081", "http://192.168.132.11:8081/"]
    res = client.post(
        "/api/sessions",
        json={
            "mode": "live",
            "permission_mode": permission,
            "target_url": scope[-1],
            "scope": scope,
            "instructions": "control terminal test",
            "title": "control terminal test",
            "recon": False,
        },
    )
    assert res.status_code == 201, res.text
    sid = res.json()["id"]
    deadline = time.time() + 8
    while time.time() < deadline:
        if client.get(f"/api/sessions/{sid}").json()["status"] in {"completed", "failed", "stopped"}:
            break
        time.sleep(0.05)
    return sid


def _register(client, sid):
    res = client.post(
        f"/api/sessions/{sid}/control/hosts",
        json={
            "name": "192.168.132.11 · CGI gate",
            "url": "http://192.168.132.11:8081/",
            "request_target": "/cgi-bin/.%2e/%2e%2e/%2e%2e/%2e%2e/tmp/.hc/gate.sh",
            "root": "/",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["host"]


def test_host_registry_scope_validation_and_attacker_host(tmp_path):
    manager, tools, client = _setup(tmp_path)
    with client:
        sid = _session(client)
        listed = client.get(f"/api/sessions/{sid}/control/hosts")
        assert listed.status_code == 200
        hosts = listed.json()["hosts"]
        assert len(hosts) == 1
        assert hosts[0]["id"] == "attacker"
        assert hosts[0]["kind"] == "attacker"
        assert hosts[0]["root"] == f"/workspace/sessions/{sid}"

        host = _register(client, sid)
        assert host["id"].startswith("ctl-")
        assert host["address"] == "192.168.132.11:8081"
        assert host["node_id"] == "host:192.168.132.11"
        assert host["transport"] == "http_shell"
        assert host["root"] == "/"
        listed2 = client.get(f"/api/sessions/{sid}/control/hosts").json()["hosts"]
        assert [item["id"] for item in listed2] == ["attacker", host["id"]]

        outside = client.post(
            f"/api/sessions/{sid}/control/hosts",
            json={
                "name": "outside",
                "url": "http://192.0.2.99:8081/",
                "request_target": "/x",
            },
        )
        assert outside.status_code == 400
        assert "scope" in outside.json()["detail"]

        bad_target = client.post(
            f"/api/sessions/{sid}/control/hosts",
            json={
                "name": "bad",
                "url": "http://192.168.132.11:8081/",
                "request_target": "relative",
            },
        )
        assert bad_target.status_code == 400

        deleted = client.delete(f"/api/sessions/{sid}/control/hosts/{host['id']}")
        assert deleted.status_code == 200
        assert [item["id"] for item in client.get(f"/api/sessions/{sid}/control/hosts").json()["hosts"]] == ["attacker"]
        assert client.delete(f"/api/sessions/{sid}/control/hosts/{host['id']}").status_code == 400
        assert client.delete(f"/api/sessions/{sid}/control/hosts/attacker").status_code == 400

        sandbox_sid = _session(client, permission="sandbox")
        assert client.get(f"/api/sessions/{sandbox_sid}/control/hosts").status_code == 400
        assert client.post(
            f"/api/sessions/{sandbox_sid}/control/hosts",
            json={"name": "x", "url": "http://192.168.132.11:8081/", "request_target": "/x"},
        ).status_code == 400


def test_remote_http_shell_records_events_and_marks_host_ready(tmp_path, monkeypatch):
    manager, tools, client = _setup(tmp_path)
    calls = []

    def fake_curl(host, body, timeout_s):
        text = body.decode("utf-8")
        calls.append((host["id"], text))
        marker = re.search(r"__HC_[0-9a-f]+__", text).group(0)
        if "FAIL_REMOTE" in text:
            return 0, f"partial output\n\n{marker}7__\n", ""
        if "SSH_ERR" in text:
            return 0, f"\n{marker}127__\n", "bash: nope: command not found\n"
        first = text.splitlines()[0]
        return 0, f"remote-ok:{first}\n\n{marker}0__\n", ""

    monkeypatch.setattr(control_center, "_curl_http_shell", fake_curl)
    with client:
        sid = _session(client)
        host = _register(client, sid)

        # Attacker host remains the default target.
        default = client.post(f"/api/sessions/{sid}/console/exec", json={"command": "id"})
        assert default.status_code == 200 and default.json()["ok"] is True
        assert default.json()["host"]["id"] == "attacker"
        assert tools.calls[-1][0] == "run_shell"

        remote = client.post(
            f"/api/sessions/{sid}/console/exec",
            json={"command": "whoami", "host_id": host["id"]},
        )
        assert remote.status_code == 200, remote.text
        body = remote.json()
        assert body["ok"] is True and body["exit_code"] == 0
        assert body["stdout"] == "remote-ok:whoami\n"
        assert body["transport"] == "http_shell"
        assert body["host"]["id"] == host["id"]
        assert calls and calls[0][0] == host["id"]
        assert "whoami" in calls[0][1]

        failed = client.post(
            f"/api/sessions/{sid}/console/exec",
            json={"command": "FAIL_REMOTE", "host_id": host["id"]},
        ).json()
        assert failed["ok"] is False and failed["exit_code"] == 7
        assert failed["stdout"] == "partial output\n"
        assert "exit code 7" in failed["error"]

        missing = client.post(
            f"/api/sessions/{sid}/console/exec",
            json={"command": "SSH_ERR", "host_id": host["id"]},
        ).json()
        assert missing["ok"] is False and missing["exit_code"] == 127
        assert "command not found" in missing["stderr"]
        assert "exit code 127" in missing["error"]

        snapshot = client.get(f"/api/sessions/{sid}").json()
        operator_calls = [e for e in snapshot["events"] if e["event"] == "tool_call" and e["agent"] == "operator"]
        assert len(operator_calls) == 4
        remote_call = operator_calls[-1]
        args = remote_call["args_summary"]
        assert host["id"] in args and "SSH_ERR" in args and host["name"] in args
        listed = client.get(f"/api/sessions/{sid}/control/hosts").json()["hosts"]
        remote_view = next(item for item in listed if item["id"] == host["id"])
        assert remote_view["status"] == "error"
        assert "127" in remote_view["last_error"]

        ok_again = client.post(
            f"/api/sessions/{sid}/console/exec",
            json={"command": "echo again", "host_id": host["id"]},
        ).json()
        assert ok_again["ok"] is True
        remote_view = next(
            item for item in client.get(f"/api/sessions/{sid}/control/hosts").json()["hosts"]
            if item["id"] == host["id"]
        )
        assert remote_view["status"] == "ready"
        assert remote_view["last_ok_at"]


def _fake_shell_factory(record, responses):
    def fake_raw_shell(state, host, command, timeout_s=30.0, *, max_output=1_000_000):
        record.append((host["id"], command))
        for predicate, output in responses:
            if predicate(command):
                result = {
                    "ok": True, "exit_code": 0, "stdout": "", "stderr": "",
                    "truncated": False, "error": None, "duration_ms": 1, "transport": host["transport"],
                }
                result.update(output)
                if result["exit_code"] != 0 and result["error"] is None:
                    result["error"] = f"exit code {result['exit_code']}"
                    result["ok"] = False
                return result
        raise AssertionError("unexpected shell command: " + command[:240])
    return fake_raw_shell


def test_file_manager_listing_reading_writing_and_guards(tmp_path, monkeypatch):
    manager, tools, client = _setup(tmp_path)
    with client:
        sid = _session(client)
        host = _register(client, sid)
        host_id = host["id"]
        record = []
        payload = b"hello-control\n"
        encoded = base64.b64encode(payload).decode()
        chunk_b64 = encoded

        listing = (
            "f\t5\t644 1700000000\tbeta.txt\n"
            "d\t0\t755 1700000001\tsub\n"
            "f\t12\t600 1700000002\talpha.sh\n"
        )
        responses = [
            (lambda c: "for __f in" in c, {"stdout": listing}),
            (lambda c: c.startswith("if [ -f") and "wc -c" in c, {"stdout": str(len(payload))}),
            (lambda c: "tail -c +" in c, {"stdout": base64.b64encode(payload).decode()}),
            (lambda c: c.startswith("if [ -e") and "exit 9" in c, {"exit_code": 9}),
            (lambda c: "mkdir -p --" in c and ": >" in c, {"stdout": ""}),
            (lambda c: "base64 -d >>" in c, {"stdout": ""}),
            (lambda c: c.startswith("wc -c <") and "tr -d" in c, {"stdout": str(len(payload))}),
            (lambda c: "mkdir -p --" in c, {"stdout": ""}),
            (lambda c: "rm -f" in c and "rmdir" in c, {"stdout": ""}),
        ]
        monkeypatch.setattr(control_center, "raw_shell", _fake_shell_factory(record, responses))

        res = client.get(f"/api/sessions/{sid}/control/hosts/{host_id}/files", params={"path": "/var/www"})
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["path"] == "/var/www"
        assert [e["name"] for e in data["entries"]] == ["sub", "alpha.sh", "beta.txt"]
        assert data["entries"][0]["type"] == "dir"
        assert data["entries"][1]["size"] == 12 and data["entries"][1]["mode"] == "600"
        assert data["entries"][1]["modified"] == 1700000002

        content = client.get(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/content", params={"path": "/var/www/beta.txt"}
        )
        assert content.status_code == 200, content.text
        cbody = content.json()
        assert cbody["encoding"] == "utf-8" and cbody["content"] == payload.decode()
        assert cbody["size"] == len(payload) and cbody["truncated"] is False

        created = client.post(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/upload",
            json={"path": "/var/www/new.bin", "content_base64": encoded, "overwrite": True},
        )
        assert created.status_code == 200, created.text
        assert created.json()["size"] == len(payload)
        append_cmds = [c for _, c in record if "base64 -d >>" in c]
        assert len(append_cmds) == 1 and chunk_b64 in append_cmds[0]
        assert ": > '/var/www/new.bin'" in append_cmds[0] or "/var/www/new.bin" in record[4][1]

        exists = client.post(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/upload",
            json={"path": "/var/www/existing.txt", "content_base64": encoded, "overwrite": False},
        )
        assert exists.status_code == 400 and "已存在" in exists.json()["detail"]

        made = client.post(f"/api/sessions/{sid}/control/hosts/{host_id}/files/mkdir", json={"path": "/var/www/newdir"})
        assert made.status_code == 200 and made.json()["path"] == "/var/www/newdir"

        removed = client.post(f"/api/sessions/{sid}/control/hosts/{host_id}/files/delete", json={"path": "/var/www/new.bin"})
        assert removed.status_code == 200 and removed.json()["deleted"] is True

        # Root confinement and path normalization.
        assert control_center.normalize_path(host, "/var/www/../../etc/passwd") == "/etc/passwd"
        attacker = control_center.attacker_host(manager.get(sid))
        assert control_center.normalize_path(attacker, "notes/a.txt").endswith("/notes/a.txt")
        with pytest.raises(ValueError):
            control_center.normalize_path(attacker, "/etc/passwd")
        root_delete = client.post(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/delete", json={"path": "/"}
        )
        assert root_delete.status_code == 400

        # Unknown host / forbidden binary payload / oversized scalar fields.
        assert client.get(f"/api/sessions/{sid}/control/hosts/nope/files").status_code == 400
        bad = client.post(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/upload",
            json={"path": "/var/www/x", "content_base64": "!!not-base64!!"},
        )
        assert bad.status_code == 400

        # Rename happy-path with a separate fake script.
        rename_record = []
        rename_responses = [(lambda c: "mv " in c, {"stdout": ""})]
        monkeypatch.setattr(control_center, "raw_shell", _fake_shell_factory(rename_record, rename_responses))
        renamed = client.post(
            f"/api/sessions/{sid}/control/hosts/{host_id}/files/rename",
            json={"path": "/var/www/a.txt", "new_path": "/var/www/b.txt"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["new_path"] == "/var/www/b.txt"
        assert "mv /var/www/a.txt /var/www/b.txt" in rename_record[0][1]

        # File-manager actions belong to the unified operator audit timeline.
        snapshot = client.get(f"/api/sessions/{sid}").json()
        events = snapshot["events"]
        audit_calls = [
            e
            for e in events
            if e.get("event") == "tool_call"
            and str(e.get("tool") or "").startswith("control_file_")
        ]
        audit_results = [
            e
            for e in events
            if e.get("event") == "tool_result"
            and str(e.get("tool") or "").startswith("control_file_")
        ]
        assert {
            "control_file_list",
            "control_file_read",
            "control_file_upload",
            "control_file_mkdir",
            "control_file_delete",
            "control_file_rename",
        } <= {e["tool"] for e in audit_calls}
        assert len(audit_calls) == len(audit_results)
        assert all(e.get("agent") == "operator" for e in [*audit_calls, *audit_results])
        serialized = json.dumps(audit_calls + audit_results, ensure_ascii=False)
        assert encoded not in serialized
        assert "hello-control" not in serialized
        write_call = next(e for e in audit_calls if e["tool"] == "control_file_upload")
        write_args = json.loads(write_call["args_summary"])
        assert "content_base64" not in write_args
        assert write_args["payload_chars"] == len(encoded)
        assert write_args["encoding"] == "base64"
        assert write_args["host_id"] == host_id
        write_result = next(
            e for e in audit_results if e["tool"] == "control_file_upload"
        )
        write_summary = json.loads(write_result["result_summary"])
        assert write_summary["ok"] is True
        assert write_summary["size"] == len(payload)
        assert write_summary["written"] == len(payload)


def test_http_shell_transport_parses_markers_and_errors(tmp_path, monkeypatch):
    state = type("State", (), {"id": "sess-test", "scope": ["192.168.132.11:8081"], "mode": "live", "permission_mode": "full"})()
    host = {"id": "ctl-x", "kind": "remote", "transport": "http_shell", "url": "http://192.168.132.11:8081/", "request_target": "/gate"}
    captured = {}

    def fake_curl(h, body, timeout_s):
        captured["body"] = body.decode()
        marker = re.search(r"__HC_[0-9a-f]+__", captured["body"]).group(0)
        return 0, f"line1\nline2\n\n{marker}0__\n", ""

    monkeypatch.setattr(control_center, "_curl_http_shell", fake_curl)
    res = control_center.run_http_shell(host, "echo line1; echo line2", 12)
    assert res["ok"] is True and res["exit_code"] == 0
    assert res["stdout"] == "line1\nline2\n"
    assert "echo line1; echo line2" in captured["body"]
    assert "__hc_rc=$?" in captured["body"]

    def fake_timeout(h, body, timeout_s):
        return 28, "", "Operation timed out after 1000 milliseconds"

    monkeypatch.setattr(control_center, "_curl_http_shell", fake_timeout)
    timed = control_center.run_http_shell(host, "sleep 99", 1)
    assert timed["ok"] is False and timed["exit_code"] is None
    assert "timeout after 1s" in timed["error"]

    def fake_closed(h, body, timeout_s):
        return 0, "", ""

    monkeypatch.setattr(control_center, "_curl_http_shell", fake_closed)
    closed = control_center.run_http_shell(host, "exit 0", 5)
    assert closed["ok"] is False and "exit marker" in closed["error"]
