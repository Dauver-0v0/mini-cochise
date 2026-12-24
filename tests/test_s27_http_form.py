"""S27: opt-in HTTP form auto-fill (DVWA CSRF token / submit button) tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from mini_cochise.lab import CommandResult, LabLog
from mini_cochise.tools import ToolRegistry
from mini_cochise.tools.http_form import (
    COOKIE_JAR_NAME_RE,
    HttpFormError,
    normalize_user_fields,
    parse_forms,
    prepare_form_submission,
)
from mini_cochise.tools.pivot import PivotRecord

BASE = "http://192.168.56.101:8080"
LOGIN_URL = f"{BASE}/login.php"
EXEC_URL = f"{BASE}/vulnerabilities/exec/"

LOGIN_HTML = """<!doctype html>
<html><body>
<h1>Login</h1>
<form action="login.php" method="post">
  <input type="hidden" name="user_token" value="server-csrf-token-123">
  <input type="text" name="username" value="">
  <input type="password" name="password" value="">
  <input type="submit" name="Submit" value="Login">
</form>
</body></html>"""

EXEC_HTML = """<!doctype html>
<html><body>
<form action="" method="POST">
  <input type="text" name="ip" size="30">
  <input type="hidden" name="user_token" value="exec-csrf-token-789">
  <input type="submit" name="Submit" value="Submit">
</form>
</body></html>"""


class FakeRunner:
    """Legacy fake: accepts only ``(args, timeout_s=..., cwd=...)``, never env."""

    def __init__(self, responses: list[Any]):
        self.responses = list(responses)
        self.calls: list[SimpleNamespace] = []

    def run(self, args: Any, *, timeout_s: float = 120, cwd: Any = None) -> CommandResult:
        self.calls.append(
            SimpleNamespace(args=[str(part) for part in args], timeout_s=timeout_s, cwd=cwd)
        )
        if not self.responses:
            raise AssertionError("unexpected extra runner call")
        response = self.responses.pop(0)
        if isinstance(response, CommandResult):
            return response
        return CommandResult(0, response, "")


def _raw(body: str, status: str = "200 OK", content_type: str = "text/html; charset=utf-8") -> str:
    return f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n\r\n{body}"


def _registry(runner: Any, tmp_path, scope: list[str] | None = None) -> ToolRegistry:
    return ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        scope=scope or ["192.168.56.101:8080"],
        logger=LabLog(tmp_path / "lab.jsonl"),
    )


def _flag_value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _headers(args: list[str]) -> list[str]:
    return [args[index + 1] for index, value in enumerate(args) if value == "-H"]


def _form_pairs(args: list[str]) -> list[tuple[str, str]]:
    raw = _flag_value(args, "--data-raw")
    return parse_qsl(raw, keep_blank_values=True)


def _form_dict(args: list[str]) -> dict[str, str]:
    return dict(_form_pairs(args))


def test_auto_form_login_fills_csrf_and_submit_with_override_and_cookie_jar(tmp_path) -> None:
    runner = FakeRunner([_raw(LOGIN_HTML), _raw("welcome-dashboard", content_type="text/plain")])
    registry = _registry(runner, tmp_path)

    result = registry.http_request(
        "post",
        LOGIN_URL,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-From": "agent",
        },
        body={
            "username": "admin",
            "password": "pw-value-xyz",
            "user_token": "override-token-456",
        },
        auto_form=True,
        cookie_jar="dvwa",
    )

    assert result.ok is True, result.error
    assert result.output["status_code"] == 200
    assert result.output["body"] == "welcome-dashboard"
    assert result.output["url"] == LOGIN_URL
    assert result.output["auto_form"] == {
        "enabled": True,
        "page_url": LOGIN_URL,
        "action": LOGIN_URL,
        "method": "POST",
        # user_token was user-supplied here (override), so only Submit is auto-filled.
        "auto_filled": ["Submit"],
        "cookie_jar": "dvwa",
    }

    assert len(runner.calls) == 2
    get_args, post_args = runner.calls[0].args, runner.calls[1].args
    assert get_args[:4] == ["docker", "exec", "mini-attacker", "curl"]
    assert _flag_value(get_args, "-X") == "GET"
    assert "--data-raw" not in get_args
    assert get_args[-1] == LOGIN_URL
    # [Content-]Type/body headers are stripped from the page GET, other headers stay.
    assert any("X-From: agent" == header for header in _headers(get_args))
    assert not any(header.lower().startswith("content-type:") for header in _headers(get_args))

    assert _flag_value(post_args, "-X") == "POST"
    assert post_args[-1] == LOGIN_URL
    assert any("X-From: agent" == header for header in _headers(post_args))
    assert any(
        header.lower().startswith("content-type: application/x-www-form-urlencoded")
        for header in _headers(post_args)
    )

    get_jar = _flag_value(get_args, "-c")
    post_jar = _flag_value(post_args, "-c")
    assert get_jar == post_jar == _flag_value(get_args, "-b") == _flag_value(post_args, "-b")
    assert COOKIE_JAR_NAME_RE.fullmatch("dvwa")
    assert get_jar.startswith("/tmp/mc-http-") and get_jar.endswith("-dvwa.cookies")
    assert len(get_jar.split("/tmp/mc-http-", 1)[1].split("-", 1)[0]) > 0

    pairs = _form_pairs(post_args)
    assert [name for name, _value in pairs] == [
        "user_token",
        "username",
        "password",
        "Submit",
    ]
    data = dict(pairs)
    assert data["user_token"] == "override-token-456"
    assert data["username"] == "admin"
    assert data["password"] == "pw-value-xyz"
    assert data["Submit"] == "Login"
    assert "server-csrf-token-123" not in _flag_value(post_args, "--data-raw")

    # No raw login page HTML, hidden CSRF value or password leaks into output/logs.
    result_text = json.dumps(result.output, ensure_ascii=False)
    assert "<form" not in result_text
    assert "server-csrf-token-123" not in result_text
    assert "override-token-456" not in result_text
    log_text = (tmp_path / "lab.jsonl").read_text(encoding="utf-8")
    assert "<form" not in log_text
    assert "server-csrf-token-123" not in log_text
    assert "override-token-456" not in log_text
    assert "pw-value-xyz" not in log_text
    event = json.loads(log_text.splitlines()[-1])
    assert event["tool"] == "http_request"
    assert event["detail"]["auto_form"]["auto_filled"] == ["Submit"]

    # Both requests get their own runner timeout derived from timeout_s.
    assert [call.timeout_s for call in runner.calls] == [15.0, 15.0]


def test_auto_form_p08_adds_missing_submit_for_urlencoded_string_body(tmp_path) -> None:
    runner = FakeRunner([_raw(EXEC_HTML), _raw("Command output: uid=33(www-data)")])
    registry = _registry(runner, tmp_path)

    result = registry.call(
        "http_request",
        {
            "method": "POST",
            "url": EXEC_URL,
            "headers": {"Content-Type": "application/x-www-form-urlencoded"},
            "body": "ip=127.0.0.1",
            "auto_form": True,
        },
    )

    assert result.ok is True, result.error
    assert len(runner.calls) == 2
    post_args = runner.calls[1].args
    pairs = _form_pairs(post_args)
    assert pairs == [
        ("ip", "127.0.0.1"),
        ("user_token", "exec-csrf-token-789"),
        ("Submit", "Submit"),
    ]
    assert result.output["auto_form"] == {
        "enabled": True,
        "page_url": EXEC_URL,
        "action": EXEC_URL,
        "method": "POST",
        "auto_filled": ["user_token", "Submit"],
        "cookie_jar": "default",
    }
    assert _flag_value(post_args, "-c").endswith("-default.cookies")


def test_auto_form_does_not_duplicate_explicit_submit_and_handles_none_body(tmp_path) -> None:
    runner = FakeRunner([_raw(EXEC_HTML), _raw("ok-1"), _raw(EXEC_HTML), _raw("ok-2")])
    registry = _registry(runner, tmp_path)
    explicit = registry.http_request(
        "POST", EXEC_URL, body="ip=127.0.0.1&Submit=Run", auto_form=True
    )
    assert explicit.ok is True, explicit.error
    pairs = _form_pairs(runner.calls[1].args)
    assert pairs == [
        ("ip", "127.0.0.1"),
        ("user_token", "exec-csrf-token-789"),
        ("Submit", "Run"),
    ]
    assert explicit.output["auto_form"]["auto_filled"] == ["user_token"]

    empty = registry.http_request("POST", EXEC_URL, body=None, auto_form=True)
    assert empty.ok is True, empty.error
    assert _form_dict(runner.calls[3].args) == {
        "user_token": "exec-csrf-token-789",
        "ip": "",
        "Submit": "Submit",
    }
    assert empty.output["auto_form"]["auto_filled"] == ["ip", "user_token", "Submit"]


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"Content-Type": "application/json"}, {"username": "a"}),
        ({"Content-Type": "application/json; charset=utf-8"}, {"username": "a"}),
        ({}, '{"username": "a"}'),
        ({"Content-Type": "application/x-www-form-urlencoded"}, '{"username": "a"}'),
        ({"Content-Type": "multipart/form-data; boundary=x"}, "username=a"),
        ({}, [("username", "a")]),
        ({}, "username"),
    ],
)
def test_auto_form_rejects_json_multipart_and_non_urlencoded_bodies_without_requests(
    tmp_path, headers, body
) -> None:
    runner = FakeRunner([])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, headers=headers, body=body, auto_form=True
    )
    assert result.ok is False
    assert "auto_form" in (result.error or "")
    assert runner.calls == []


@pytest.mark.parametrize("bad_auto_form", ["yes", 1, 0, None])
def test_auto_form_must_be_bool(tmp_path, bad_auto_form) -> None:
    runner = FakeRunner([])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, body={"username": "a"}, auto_form=bad_auto_form
    )
    assert result.ok is False and "boolean" in (result.error or "")
    assert runner.calls == []


@pytest.mark.parametrize("bad_jar", ["../x", "a b", "jar.name", "x" * 33, "jar/slash", "j" * 33])
def test_cookie_jar_rejects_unsafe_names(tmp_path, bad_jar) -> None:
    runner = FakeRunner([])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "GET", LOGIN_URL, auto_form=True, cookie_jar=bad_jar
    )
    assert result.ok is False and "cookie_jar" in (result.error or "")
    assert runner.calls == []


@pytest.mark.parametrize("bad_jar", [None, 123, ["jar"]])
def test_cookie_jar_must_be_a_string(tmp_path, bad_jar) -> None:
    runner = FakeRunner([])
    registry = _registry(runner, tmp_path)
    result = registry.http_request("GET", LOGIN_URL, auto_form=True, cookie_jar=bad_jar)
    assert result.ok is False and "cookie_jar" in (result.error or "")
    assert runner.calls == []


def test_auto_form_no_overlap_fails_without_post_or_html_leak(tmp_path) -> None:
    runner = FakeRunner([_raw(LOGIN_HTML)])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, body={"foreign_field": "x"}, auto_form=True
    )
    assert result.ok is False
    assert "field names" in (result.error or "")
    assert len(runner.calls) == 1
    assert _flag_value(runner.calls[0].args, "-X") == "GET"
    text = (result.error or "") + json.dumps(result.output)
    assert "<form" not in text and "server-csrf-token-123" not in text
    assert "foreign_field" not in (result.error or "")
    log_text = (tmp_path / "lab.jsonl").read_text(encoding="utf-8")
    assert "<form" not in log_text and "server-csrf-token-123" not in log_text


def test_auto_form_rejects_out_of_scope_action_without_posting(tmp_path) -> None:
    html = """<form action="http://10.9.9.9:9999/collect" method="post">
      <input name="username" value=""><input type="submit" name="Submit" value="Go">
    </form>"""
    runner = FakeRunner([_raw(html)])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, body={"username": "admin"}, auto_form=True
    )
    assert result.ok is False
    assert "scope" in (result.error or "").lower()
    assert len(runner.calls) == 1
    assert _flag_value(runner.calls[0].args, "-X") == "GET"


@pytest.mark.parametrize("action", ["javascript:alert(1)", "file:///etc/passwd", "data:text/html,x"])
def test_auto_form_rejects_dangerous_action_schemes_without_posting(tmp_path, action) -> None:
    html = f"""<form action="{action}" method="post">
      <input name="username" value=""><input type="submit" name="Submit" value="Go">
    </form>"""
    runner = FakeRunner([_raw(html)])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, body={"username": "admin"}, auto_form=True
    )
    assert result.ok is False
    assert "http/https" in (result.error or "")
    assert len(runner.calls) == 1


def test_auto_form_rejects_get_only_forms_and_ambiguous_ties(tmp_path) -> None:
    get_form = """<form action="login.php" method="get">
      <input name="username"><input type="submit" name="Submit" value="Go"></form>"""
    runner = FakeRunner([_raw(get_form)])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST", LOGIN_URL, body={"username": "admin"}, auto_form=True
    )
    assert result.ok is False and "no POST form" in (result.error or "")
    assert len(runner.calls) == 1

    tie_forms = """<form action="login.php" method="post">
        <input name="username"><input name="alpha" value="1">
        <input type="submit" name="go1" value="One"></form>
      <form action="login.php" method="post">
        <input name="username"><input name="beta" value="2">
        <input type="submit" name="go2" value="Two"></form>"""
    runner2 = FakeRunner([_raw(tie_forms)])
    registry2 = _registry(runner2, tmp_path)
    tied = registry2.http_request(
        "POST", LOGIN_URL, body={"username": "admin"}, auto_form=True
    )
    assert tied.ok is False and "uniquely" in (tied.error or "")
    assert len(runner2.calls) == 1


def test_auto_form_prefers_same_path_form_with_highest_overlap(tmp_path) -> None:
    html = """<form action="/search" method="post">
        <input name="q"><input type="submit" name="go" value="Search"></form>
      <form action="/other.php" method="post">
        <input name="username" value=""><input name="username" value="">
        <input type="submit" name="Submit" value="Wrong"></form>
      <form action="login.php" method="post">
        <input type="hidden" name="user_token" value="login-token">
        <input name="username" value=""><input name="password" value="">
        <input type="submit" name="Submit" value="Login"></form>"""
    runner = FakeRunner([_raw(html), _raw("ok")])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST",
        LOGIN_URL,
        body={"username": "admin", "password": "pw"},
        auto_form=True,
        cookie_jar="login",
    )
    assert result.ok is True, result.error
    assert len(runner.calls) == 2
    assert _form_pairs(runner.calls[1].args) == [
        ("user_token", "login-token"),
        ("username", "admin"),
        ("password", "pw"),
        ("Submit", "Login"),
    ]
    assert result.output["auto_form"]["action"] == LOGIN_URL
    assert result.output["auto_form"]["auto_filled"] == ["user_token", "Submit"]


def test_auto_form_parser_handles_hidden_select_textarea_button_and_ignores_disabled(tmp_path) -> None:
    url = f"{BASE}/account/login"
    html = """<!doctype html>
      <form action="/account/login" method="POST">
        <input type="hidden" name="csrf" value="server-token">
        <input type="hidden" name="disabled_field" value="nope" disabled>
        <input type="file" name="upload">
        <input type="image" name="img" src="x.png">
        <input type="checkbox" name="unchecked" value="no">
        <input type="checkbox" name="checked" value="yes" checked>
        <input type="radio" name="radio" value="r1"><input type="radio" name="radio" value="r2" checked>
        <select name="role">
          <option value="guest">Guest</option>
          <option value="admin" selected>Admin</option>
          <option value="root">Root</option>
        </select>
        <select name="single"><option>First Label</option><option>Second</option></select>
        <textarea name="note">hello &amp; bye</textarea>
        <button name="go">Go</button>
        <button type="button" name="ignored_button" value="x">Ignored</button>
      </form>"""
    runner = FakeRunner([_raw(html), _raw("ok")])
    registry = _registry(runner, tmp_path)
    result = registry.http_request(
        "POST",
        url,
        body={"csrf": "user-token", "role": "user"},
        auto_form=True,
    )
    assert result.ok is True, result.error
    assert len(runner.calls) == 2
    assert _form_pairs(runner.calls[1].args) == [
        ("csrf", "user-token"),
        ("checked", "yes"),
        ("radio", "r2"),
        ("role", "user"),
        ("single", "First Label"),
        ("note", "hello & bye"),
        ("go", "Go"),
    ]
    assert result.output["auto_form"]["auto_filled"] == [
        "checked",
        "radio",
        "single",
        "note",
        "go",
    ]
    assert "server-token" not in json.dumps(result.output)
    assert "nope" not in json.dumps(result.output)
    assert "ignored_button" not in _flag_value(runner.calls[1].args, "--data-raw")


def test_auto_form_sole_form_with_empty_body_can_be_submitted(tmp_path) -> None:
    html = """<form action="/login.php" method="post">
        <input type="hidden" name="user_token" value="tok">
        <input type="submit" name="Submit" value="Submit"></form>"""
    runner = FakeRunner([_raw(html), _raw("ok")])
    registry = _registry(runner, tmp_path)
    result = registry.http_request("POST", LOGIN_URL, body=None, auto_form=True)
    assert result.ok is True, result.error
    assert _form_pairs(runner.calls[1].args) == [("user_token", "tok"), ("Submit", "Submit")]
    assert result.output["auto_form"]["auto_filled"] == ["user_token", "Submit"]


def test_auto_form_true_get_only_attaches_jar_and_safe_metadata(tmp_path) -> None:
    runner = FakeRunner([_raw("plain-body", content_type="text/plain")])
    registry = _registry(runner, tmp_path)
    result = registry.http_request("GET", LOGIN_URL, auto_form=True)
    assert result.ok is True, result.error
    assert len(runner.calls) == 1
    args = runner.calls[0].args
    assert _flag_value(args, "-X") == "GET"
    assert "--data-raw" not in args
    jar = _flag_value(args, "-c")
    assert jar == _flag_value(args, "-b") and jar.endswith("-default.cookies")
    assert result.output["url"] == LOGIN_URL
    assert result.output["auto_form"] == {
        "enabled": True,
        "page_url": LOGIN_URL,
        "action": LOGIN_URL,
        "method": "GET",
        "auto_filled": [],
        "cookie_jar": "default",
    }


def test_cookie_jar_paths_are_per_registry_instance_and_per_jar_name(tmp_path) -> None:
    def jar_from(registry: ToolRegistry, jar: str = "") -> str:
        runner = FakeRunner([_raw("ok", content_type="text/plain")])
        registry.runner = runner
        result = registry.http_request(
            "GET", LOGIN_URL, auto_form=True, cookie_jar=jar
        )
        assert result.ok is True, result.error
        return _flag_value(runner.calls[0].args, "-c")

    registry_a = _registry(FakeRunner([]), tmp_path)
    registry_b = _registry(FakeRunner([]), tmp_path)
    a_default = jar_from(registry_a)
    a_other = jar_from(registry_a, "second")
    a_default_again = jar_from(registry_a)
    b_default = jar_from(registry_b)

    assert a_default == a_default_again
    assert a_default != a_other
    assert a_default != b_default
    assert a_default.endswith("-default.cookies")
    assert a_other.endswith("-second.cookies")


def test_auto_form_false_legacy_requests_and_output_are_unchanged(tmp_path) -> None:
    runner = FakeRunner(
        [
            _raw("hello", content_type="text/plain"),
            _raw("created", status="201 Created", content_type="application/json"),
            _raw("still-legacy", content_type="text/plain"),
        ]
    )
    registry = _registry(runner, tmp_path)

    get_result = registry.http_request("GET", f"{BASE}/login.php")
    assert get_result.ok is True
    assert runner.calls[0].args == [
        "docker",
        "exec",
        "mini-attacker",
        "curl",
        "-sS",
        "-i",
        "--max-time",
        "10",
        "-X",
        "GET",
        f"{BASE}/login.php",
    ]
    assert set(get_result.output) == {"status_code", "headers", "body", "truncated", "url"}

    post_result = registry.http_request(
        "POST",
        f"{BASE}/api",
        headers={"X-A": "1"},
        body={"k": "v"},
    )
    assert post_result.ok is True
    assert runner.calls[1].args == [
        "docker",
        "exec",
        "mini-attacker",
        "curl",
        "-sS",
        "-i",
        "--max-time",
        "10",
        "-X",
        "POST",
        "-H",
        "X-A: 1",
        "-H",
        "Content-Type: application/json",
        "--data-raw",
        '{"k": "v"}',
        f"{BASE}/api",
    ]
    assert set(post_result.output) == {"status_code", "headers", "body", "truncated", "url"}

    # A plain request without cookie_jar keeps legacy bytes; an explicit
    # cookie_jar persists/reuses cookies even without auto_form (for example a
    # post-login GET in the same authenticated session).  Form metadata remains
    # exclusive to auto_form=True.
    legacy_with_jar = registry.http_request(
        "GET", f"{BASE}/login.php", cookie_jar="ignored", auto_form=False
    )
    assert legacy_with_jar.ok is True
    assert "auto_form" not in legacy_with_jar.output
    jar_args = runner.calls[2].args
    assert jar_args.count("-c") == 1 and jar_args.count("-b") == 1
    cookie_path = jar_args[jar_args.index("-c") + 1]
    assert cookie_path.endswith("-ignored.cookies")
    assert jar_args[jar_args.index("-b") + 1] == cookie_path


def test_auto_form_combines_with_pivot_socks_cookie_jar_and_scope_guard(tmp_path) -> None:
    html = """<form action="login.php" method="post">
        <input type="hidden" name="user_token" value="pivot-token">
        <input name="username" value="">
        <input type="submit" name="Submit" value="Login"></form>"""
    runner = FakeRunner([_raw(html), _raw("pivot-login-ok")])
    registry = _registry(runner, tmp_path, scope=["10.0.0.6:8080"])
    registry._pivots["pv-test"] = PivotRecord(
        pivot_id="pv-test",
        host="10.0.0.6",
        port=22,
        username="ops",
        socks_port=1080,
        pid=4242,
        container="mini-attacker",
    )
    url = "http://10.0.0.6:8080/login.php"
    result = registry.http_request(
        "POST",
        url,
        body={"username": "admin"},
        auto_form=True,
        cookie_jar="pivotjar",
        pivot_id="pv-test",
    )
    assert result.ok is True, result.error
    assert len(runner.calls) == 2
    for index, expected_method in enumerate(("GET", "POST")):
        args = runner.calls[index].args
        assert _flag_value(args, "-X") == expected_method
        assert _flag_value(args, "--socks5-hostname") == "127.0.0.1:1080"
        jar = _flag_value(args, "-c")
        assert jar == _flag_value(args, "-b") and jar.endswith("-pivotjar.cookies")
    assert _form_pairs(runner.calls[1].args) == [
        ("user_token", "pivot-token"),
        ("username", "admin"),
        ("Submit", "Login"),
    ]
    event = json.loads((tmp_path / "lab.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert event["network"] == "pivot"
    assert event["detail"]["pivot_id"] == "pv-test"
    assert event["detail"]["socks_port"] == 1080
    assert event["detail"]["auto_form"]["action"] == url

    # Out-of-scope action stays blocked even when reaching it through a pivot.
    evil = """<form action="http://10.0.0.6:9999/steal" method="post">
        <input name="username"></form>"""
    runner2 = FakeRunner([_raw(evil)])
    registry2 = _registry(runner2, tmp_path, scope=["10.0.0.6:8080"])
    registry2._pivots["pv-test"] = PivotRecord(
        pivot_id="pv-test",
        host="10.0.0.6",
        port=22,
        username="ops",
        socks_port=1080,
        pid=4242,
        container="mini-attacker",
    )
    rejected = registry2.http_request(
        "POST",
        url,
        body={"username": "admin"},
        auto_form=True,
        pivot_id="pv-test",
    )
    assert rejected.ok is False and "scope" in (rejected.error or "").lower()
    assert len(runner2.calls) == 1


def test_parse_forms_and_normalize_helpers_are_pure() -> None:
    forms = parse_forms(
        """<form action="a.php"><input name="x" value="1"><button name="go"> Go now </button></form>"""
    )
    assert len(forms) == 1
    assert forms[0].action == "a.php" and forms[0].method == "get"
    assert forms[0].fields == [("x", "1")]
    assert forms[0].submits == [("go", "Go now")]

    assert normalize_user_fields(None) == []
    assert normalize_user_fields({"a": ["1", "2"], "b": "x y"}) == [
        ("a", "1"),
        ("a", "2"),
        ("b", "x y"),
    ]
    with pytest.raises(HttpFormError):
        normalize_user_fields('{"a": 1}')

    prepared = prepare_form_submission(
        """<form action="post.php" method="post"><input name="a" value="form">
           <input name="b" value="keep"><input type="submit" name="go" value="Go"></form>""",
        "http://192.168.56.101:8080/form.php",
        [("a", "user")],
    )
    assert prepared.action_url == "http://192.168.56.101:8080/post.php"
    assert dict(parse_qsl(prepared.body)) == {"a": "user", "b": "keep", "go": "Go"}
    assert prepared.auto_filled == ("b", "go")
    assert urlsplit(prepared.action_url).path == "/post.php"


def test_http_model_observation_leads_with_form_metadata_and_visible_text() -> None:
    from mini_cochise.executor import _model_observation
    from mini_cochise.models import ToolResult

    filler = "<div>" + ("navigation filler " * 400) + "</div>"
    body = (
        f"<html><head><title>Welcome :: DVWA</title></head><body>{filler}"
        "<div>PING 127.0.0.1</div><pre>uid=33(www-data) "
        "{\"service\": \"audit-api\", \"audit_token\": \"audit_0123456789abcdef0123456789abcdef\"}"
        "</pre></body></html>"
    )
    result = ToolResult(
        tool="http_request",
        ok=True,
        output={
            "status_code": 200,
            "url": EXEC_URL,
            "auto_form": {"enabled": True, "auto_filled": ["user_token", "Submit"]},
            "page_title": "Welcome :: DVWA",
            "headers": {"server": "Apache", "set-cookie": "secret-cookie"},
            "body": body,
            "truncated": False,
        },
    )
    observed = _model_observation("http_request", result)["output"]
    assert observed["status_code"] == 200
    assert observed["page_title"] == "Welcome :: DVWA"
    assert observed["auto_form"]["auto_filled"] == ["user_token", "Submit"]
    assert "set-cookie" not in observed["headers"]
    assert "Welcome" in observed["body_visible_preview"]
    assert "uid=33(www-data)" in observed["body_visible_tail"]
    assert "audit_token" in observed["body_visible_tail"]
    assert "<html>" not in observed["body_visible_preview"]
    assert "<pre>" not in observed["body_visible_tail"]
    assert observed["body_chars"] == len(body)
