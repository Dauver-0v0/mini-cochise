"""Multi-host operator control terminals for Mini Cochise 0.6.3.

The control center extends the operator-signed exploit console from the
attacker container to explicitly registered, already-compromised HTTP shell
endpoints (CGI/PHP-style gateways, path-traversal mapped scripts, etc.).
Every remote endpoint must be covered by the session's authorized scope.

Design notes:
* ``attacker`` is a synthesized local host backed by the hardened
  ``mini-attacker`` container and the session workspace.
* Remote hosts are stored per session under the workspace hidden directory.
  They carry a base URL + raw request-target (the gateway path), never an
  interactive credential; the operator is responsible for the extracted gate.
* Shell commands are sent as stdin to the gateway and framed with a random
  exit marker. File management intentionally decomposes into small POSIX
  shell primitives (list, chunked base64 read/write, mkdir, mv, rm) so that
  the same transport works for compact CGI/BusyBox targets.
"""

from __future__ import annotations

import base64
import binascii
import posixpath
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .lab import ATTACKER_WORKSPACE, DEFAULT_ATTACKER_CONTAINER
from .storage import atomic_write_json, read_json, utc_now_iso
from .tools.scope import is_url_in_scope

ATTACKER_HOST_ID = "attacker"
MAX_COMMAND_CHARS = 8000
MAX_TIMEOUT_S = 60.0
MAX_CONSOLE_STDOUT = 12000
MAX_TRANSFER_BYTES = 2 * 1024 * 1024
TRANSFER_CHUNK_BYTES = 12000
MAX_LIST_ENTRIES = 800
_HOST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,80}$")


def ensure_allowed(state: Any) -> None:
    """The control terminal is only for explicit live + full sessions."""

    if state.permission_mode == "qa":
        raise ValueError("qa sessions are read-only; control terminal is disabled")
    if state.mode != "live":
        raise ValueError("control terminal is available for live sessions only")
    if state.permission_mode != "full":
        raise ValueError(
            "control terminal requires full permission mode; switch the session to full first"
        )


def _workspace(state: Any) -> Path:
    return Path(ATTACKER_WORKSPACE) / "sessions" / state.id


def _hosts_file(state: Any) -> Path:
    return _workspace(state) / ".cochise" / "hosts.json"


def attacker_host(state: Any) -> dict[str, Any]:
    root = f"/workspace/sessions/{state.id}"
    return {
        "id": ATTACKER_HOST_ID,
        "name": "攻击机 · mini-attacker",
        "kind": "attacker",
        "transport": "container",
        "address": "mini-attacker",
        "status": "online",
        "controlled": True,
        "root": root,
        "node_id": None,
        "capabilities": ["shell", "files", "upload", "download"],
    }


def _load_remote_hosts(state: Any) -> list[dict[str, Any]]:
    raw = read_json(_hosts_file(state), default=[]) or []
    hosts = [dict(item) for item in raw if isinstance(item, dict) and item.get("id")]
    return hosts


def _save_remote_hosts(state: Any, hosts: list[dict[str, Any]]) -> None:
    path = _hosts_file(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, hosts)


def _public(host: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in host.items() if not key.startswith("_")}


def list_hosts(state: Any) -> list[dict[str, Any]]:
    hosts = [_public(attacker_host(state))]
    hosts.extend(
        _public(host)
        for host in sorted(
            _load_remote_hosts(state), key=lambda item: str(item.get("name") or "")
        )
    )
    return hosts


def get_host(state: Any, host_id: str | None) -> dict[str, Any]:
    if not host_id or host_id == ATTACKER_HOST_ID:
        return attacker_host(state)
    if not isinstance(host_id, str) or not _HOST_ID_RE.fullmatch(host_id):
        raise KeyError(host_id)
    for host in _load_remote_hosts(state):
        if host.get("id") == host_id:
            return host
    raise KeyError(host_id)


def _clean_text(value: Any, field: str, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must not be empty")
    if len(text) > max_len:
        raise ValueError(f"{field} must be at most {max_len} characters")
    if "\x00" in text or "\r" in text or "\n" in text:
        raise ValueError(f"{field} contains control characters")
    return text


def _normalize_root(value: Any) -> str:
    if value is None or value == "":
        return "/"
    text = _clean_text(value, "root", max_len=500)
    if not text.startswith("/"):
        raise ValueError("root must be an absolute POSIX path")
    normalized = posixpath.normpath(text)
    if not normalized.startswith("/"):
        raise ValueError("root must be an absolute POSIX path")
    return normalized


def register_host(state: Any, payload: dict[str, Any]) -> dict[str, Any]:
    ensure_allowed(state)
    name = _clean_text(payload.get("name"), "name", max_len=80)
    url = _clean_text(payload.get("url"), "url", max_len=500)
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ValueError("url is not a valid http(s) URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("url must not embed credentials")
    if parsed.fragment:
        raise ValueError("url must not contain a fragment")
    target = payload.get("request_target")
    request_target = _clean_text(target, "request_target", max_len=2000)
    if not request_target.startswith("/") or any(ch.isspace() for ch in request_target):
        raise ValueError("request_target must be a raw path starting with / and without whitespace")
    root = _normalize_root(payload.get("root"))
    node_id = payload.get("node_id")
    if node_id is not None and node_id != "":
        node_id = _clean_text(node_id, "node_id", max_len=200)
    else:
        hostname = parsed.hostname.lower()
        node_id = f"host:{hostname}"
    if not is_url_in_scope(url, list(state.scope)):
        raise ValueError("host endpoint URL is outside the session scope")
    host = {
        "id": f"ctl-{uuid.uuid4().hex[:8]}",
        "name": name,
        "kind": "remote",
        "transport": "http_shell",
        "address": parsed.netloc,
        "url": url,
        "request_target": request_target,
        "root": root,
        "node_id": node_id,
        "status": "configured",
        "controlled": True,
        "capabilities": ["shell", "files", "upload", "download"],
        "last_ok_at": None,
        "last_error": "",
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    }
    hosts = _load_remote_hosts(state)
    hosts.append(host)
    _save_remote_hosts(state, hosts)
    return _public(host)


def delete_host(state: Any, host_id: str) -> dict[str, Any]:
    if host_id == ATTACKER_HOST_ID:
        raise ValueError("the local attacker host cannot be removed")
    hosts = _load_remote_hosts(state)
    kept = [host for host in hosts if host.get("id") != host_id]
    if len(kept) == len(hosts):
        raise KeyError(host_id)
    _save_remote_hosts(state, kept)
    return {"deleted": True, "id": host_id}


def _mark_host_result(state: Any, host: dict[str, Any], ok: bool, error: str = "") -> None:
    if host.get("kind") == "attacker":
        return
    hosts = _load_remote_hosts(state)
    for stored in hosts:
        if stored.get("id") == host.get("id"):
            stored["status"] = "ready" if ok else "error"
            stored["last_error"] = "" if ok else error[:300]
            if ok:
                stored["last_ok_at"] = utc_now_iso()
            stored["updated_at"] = utc_now_iso()
            break
    try:
        _save_remote_hosts(state, hosts)
    except Exception:
        pass
    host["status"] = "ready" if ok else "error"
    host["last_error"] = "" if ok else error[:300]
    if ok:
        host["last_ok_at"] = utc_now_iso()


def _decode(data: bytes | None) -> str:
    if data is None:
        return ""
    return data.decode("utf-8", errors="replace")


def _curl_http_shell(
    host: dict[str, Any], body: bytes, timeout_s: float
) -> tuple[int, str, str]:
    """POST a raw body to the remote HTTP shell via the hardened container."""

    args = [
        "docker",
        "exec",
        "-i",
        DEFAULT_ATTACKER_CONTAINER,
        "curl",
        "--path-as-is",
        "-sS",
        "--max-time",
        f"{max(1.0, float(timeout_s)):g}",
        "-X",
        "POST",
        "--request-target",
        str(host["request_target"]),
        "--data-binary",
        "@-",
        str(host["url"]),
    ]
    try:
        completed = subprocess.run(
            args,
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(2.0, float(timeout_s)) + 8.0,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return 124, _decode(exc.stdout), _decode(exc.stderr) or "curl timed out"
    except OSError as exc:
        return 127, "", f"failed to run attacker curl: {exc}"
    return completed.returncode, _decode(completed.stdout), _decode(completed.stderr)


def run_http_shell(
    host: dict[str, Any],
    command: str,
    timeout_s: float = 30.0,
    *,
    max_output: int = MAX_CONSOLE_STDOUT,
) -> dict[str, Any]:
    """Execute a POSIX shell command through a registered HTTP gateway."""

    token = uuid.uuid4().hex[:12]
    marker = f"__HC_{token}__"
    body = (
        command
        + "\n__hc_rc=$?\nprintf '\\n"
        + marker
        + "%s__\\n' \"$__hc_rc\"\n"
    ).encode("utf-8")
    started = time.monotonic()
    curl_rc, raw_out, raw_err = _curl_http_shell(host, body, timeout_s)
    duration_ms = int((time.monotonic() - started) * 1000)
    out = raw_out
    err = raw_err
    exit_code: int | None = None
    ok = False
    error: str | None = None
    idx = out.rfind(marker)
    if idx >= 0:
        match = re.match(r"(\d+)__", out[idx + len(marker) :])
        if match:
            exit_code = int(match.group(1))
        out = out[:idx]
        if out.endswith("\n"):
            out = out[:-1]
        if out.endswith("\r"):
            out = out[:-1]
        if curl_rc != 0 and not out and not err:
            error = f"curl exited with code {curl_rc}"
        elif exit_code is None:
            error = "remote shell returned an invalid exit marker"
        elif exit_code != 0:
            error = f"exit code {exit_code}"
            ok = False
        else:
            ok = True
    elif curl_rc != 0:
        error = (
            f"timeout after {timeout_s:g}s"
            if curl_rc == 28
            else (err.strip() or f"curl exited with code {curl_rc}")
        )
    else:
        error = err.strip() or "remote shell closed without an exit marker"
    truncated = len(out) > max_output
    stdout = out[:max_output]
    stderr = err[: max_output]
    return {
        "ok": ok,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "truncated": truncated,
        "error": error,
        "duration_ms": duration_ms,
        "transport": "http_shell",
    }


def _attacker_raw_shell(state: Any, command: str, timeout_s: float) -> dict[str, Any]:
    cwd = f"/workspace/sessions/{state.id}"
    started = time.monotonic()
    try:
        completed = subprocess.run(
            [
                "docker",
                "exec",
                DEFAULT_ATTACKER_CONTAINER,
                "sh",
                "-lc",
                f"cd {shlex.quote(cwd)} && {command}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit_code": 124,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "error": f"timeout after {timeout_s:g}s",
            "duration_ms": int((time.monotonic() - started) * 1000),
            "transport": "container",
        }
    except OSError as exc:
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "error": f"failed to execute attacker container: {exc}",
            "duration_ms": int((time.monotonic() - started) * 1000),
            "transport": "container",
        }
    stdout = _decode(completed.stdout)
    stderr = _decode(completed.stderr)
    return {
        "ok": completed.returncode == 0,
        "exit_code": completed.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "truncated": False,
        "error": None if completed.returncode == 0 else f"exit code {completed.returncode}",
        "duration_ms": int((time.monotonic() - started) * 1000),
        "transport": "container",
    }


def raw_shell(
    state: Any,
    host: dict[str, Any],
    command: str,
    timeout_s: float = 30.0,
    *,
    max_output: int = 1_000_000,
) -> dict[str, Any]:
    if host.get("kind") == "attacker":
        result = _attacker_raw_shell(state, command, timeout_s)
        if len(result["stdout"]) > max_output:
            result["stdout"] = result["stdout"][:max_output]
            result["truncated"] = True
        return result
    return run_http_shell(host, command, timeout_s, max_output=max_output)


def run_host_command(
    manager: Any,
    state: Any,
    host: dict[str, Any],
    command: str,
    timeout_s: float,
) -> dict[str, Any]:
    """Execute an operator shell command on the selected host."""

    if host.get("kind") != "attacker":
        result = run_http_shell(host, command, timeout_s, max_output=MAX_CONSOLE_STDOUT)
        _mark_host_result(state, host, bool(result.get("ok")), str(result.get("error") or ""))
        return result
    started = time.monotonic()
    try:
        tools = manager._console_tools(state)
        tool_result = tools.call(
            "run_shell", {"command": command, "timeout_s": timeout_s}
        )
    except Exception as exc:  # noqa: BLE001 - become traceable tool failure
        tool_result = None
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "truncated": False,
            "error": f"console execution failed: {type(exc).__name__}: {exc}",
            "duration_ms": int((time.monotonic() - started) * 1000),
            "transport": "container",
        }
    output = tool_result.output if isinstance(tool_result.output, dict) else {}
    exit_code = output.get("exit_code")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        exit_code = None
    stdout = str(output.get("stdout") or "")
    stderr = str(output.get("stderr") or "")
    return {
        "ok": bool(tool_result.ok),
        "exit_code": exit_code,
        "stdout": stdout[:MAX_CONSOLE_STDOUT],
        "stderr": stderr[:MAX_CONSOLE_STDOUT],
        "truncated": bool(output.get("truncated")) or len(stdout) > MAX_CONSOLE_STDOUT,
        "error": str(tool_result.error) if tool_result.error else None,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "transport": "container",
    }


# --------------------------------------------------------------------------- file manager


def normalize_path(host: dict[str, Any], path: str | None) -> str:
    root = posixpath.normpath(str(host.get("root") or "/"))
    if not root.startswith("/"):
        root = "/" + root
    raw = root if path is None or str(path).strip() == "" else str(path).strip()
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("path contains control characters")
    if not raw.startswith("/"):
        raw = posixpath.join(root, raw)
    normalized = posixpath.normpath(raw)
    if not normalized.startswith("/"):
        raise ValueError("path must be absolute")
    if root != "/" and normalized != root and not normalized.startswith(root + "/"):
        raise ValueError("path is outside the host root")
    return normalized


def _op_error(result: dict[str, Any], action: str) -> ValueError:
    detail = str(result.get("error") or result.get("stderr") or "").strip()
    return ValueError(f"{action}失败：{detail[:300] or '远端命令未成功'}")


def _shell_quote(path: str) -> str:
    return shlex.quote(path)


def list_files(state: Any, host: dict[str, Any], path: str | None) -> dict[str, Any]:
    target = normalize_path(host, path)
    q = _shell_quote(target)
    script = (
        f"cd {q} 2>/dev/null || exit 3\n"
        "for __f in * .[!.]* ..?*; do\n"
        "  [ -e \"$__f\" ] || [ -L \"$__f\" ] || continue\n"
        "  if [ -d \"$__f\" ]; then __t=d; elif [ -L \"$__f\" ]; then __t=l; else __t=f; fi\n"
        "  __s=$(wc -c < \"$__f\" 2>/dev/null | tr -d ' ')\n"
        "  [ -n \"$__s\" ] || __s=0\n"
        "  __m=$(stat -c '%a %Y' \"$__f\" 2>/dev/null | tr '\\n' ' ')\n"
        "  printf '%s\\t%s\\t%s\\t%s\\n' \"$__t\" \"$__s\" \"$__m\" \"$__f\"\n"
        "done\n"
    )
    result = raw_shell(state, host, script, timeout_s=30.0)
    if not result["ok"]:
        if result["exit_code"] == 3:
            raise ValueError("目录不存在或不可读")
        raise _op_error(result, "读取目录")
    entries: list[dict[str, Any]] = []
    for line in result["stdout"].splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 4:
            continue
        kind, size_text, meta, name = parts
        if name in {"", ".", ".."}:
            continue
        meta_parts = meta.split()
        mode = meta_parts[0] if meta_parts else ""
        try:
            modified = int(float(meta_parts[1])) if len(meta_parts) > 1 else 0
        except ValueError:
            modified = 0
        try:
            size = int(size_text or 0)
        except ValueError:
            size = 0
        entries.append(
            {
                "name": name,
                "path": posixpath.join(target, name),
                "type": {"d": "dir", "f": "file", "l": "link"}.get(kind, "other"),
                "size": size,
                "mode": mode,
                "modified": modified,
            }
        )
        if len(entries) >= MAX_LIST_ENTRIES:
            break
    entries.sort(key=lambda item: (0 if item["type"] == "dir" else 1, item["name"].lower()))
    return {"host_id": host["id"], "path": target, "entries": entries, "truncated": len(entries) >= MAX_LIST_ENTRIES}


def read_file(
    state: Any,
    host: dict[str, Any],
    path: str | None,
    *,
    max_bytes: int = 512 * 1024,
) -> dict[str, Any]:
    target = normalize_path(host, path)
    q = _shell_quote(target)
    limit = max(1, min(int(max_bytes), MAX_TRANSFER_BYTES))
    stat_result = raw_shell(
        state,
        host,
        f"if [ -f {q} ]; then wc -c < {q} | tr -d ' '; else exit 4; fi",
        timeout_s=15.0,
        max_output=2000,
    )
    if not stat_result["ok"]:
        raise ValueError("文件不存在、是目录或不可读")
    try:
        size = int(stat_result["stdout"].strip() or "0")
    except ValueError as exc:
        raise ValueError("无法读取文件大小") from exc
    read_len = min(size, limit)
    data = bytearray()
    offset = 0
    while offset < read_len:
        count = min(TRANSFER_CHUNK_BYTES, read_len - offset)
        chunk = raw_shell(
            state,
            host,
            f"tail -c +{offset + 1} < {q} | head -c {count} | base64 | tr -d '\\n'",
            timeout_s=30.0,
            max_output=200_000,
        )
        if not chunk["ok"]:
            raise _op_error(chunk, "读取文件")
        try:
            raw = re.sub(r"\s+", "", chunk["stdout"])
            data.extend(base64.b64decode(raw, validate=True))
        except (binascii.Error, ValueError) as exc:
            raise ValueError("文件内容解码失败") from exc
        offset += count
    binary = bytes(data)
    encoding = "base64"
    content = base64.b64encode(binary).decode("ascii")
    if b"\x00" not in binary:
        try:
            content = binary.decode("utf-8", "strict" if len(binary) >= read_len else "ignore")
            encoding = "utf-8"
        except UnicodeDecodeError:
            content = base64.b64encode(binary).decode("ascii")
            encoding = "base64"
    return {
        "path": target,
        "size": size,
        "read_bytes": len(binary),
        "truncated": size > read_len,
        "encoding": encoding,
        "content": content,
        "host_id": host["id"],
    }


def _decode_base64(value: Any) -> bytes:
    if not isinstance(value, str):
        raise ValueError("content_base64 must be a string")
    text = re.sub(r"\s+", "", value)
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("content_base64 is not valid base64") from exc
    if len(data) > MAX_TRANSFER_BYTES:
        raise ValueError(f"file exceeds the {MAX_TRANSFER_BYTES // (1024 * 1024)} MB limit")
    return data


def write_file(
    state: Any,
    host: dict[str, Any],
    path: str | None,
    content_base64: Any,
    *,
    overwrite: bool = True,
) -> dict[str, Any]:
    target = normalize_path(host, path)
    if target == normalize_path(host, host.get("root")):
        raise ValueError("path must point to a file inside the host root")
    data = _decode_base64(content_base64)
    q = _shell_quote(target)
    parent = _shell_quote(posixpath.dirname(target) or "/")
    if not overwrite:
        check = raw_shell(
            state, host, f"if [ -e {q} ]; then exit 9; fi", timeout_s=15.0
        )
        if check["exit_code"] == 9:
            raise ValueError("目标文件已存在")
        if not check["ok"]:
            raise _op_error(check, "检查目标文件")
    prepare = raw_shell(
        state,
        host,
        f"if [ -d {q} ]; then echo IS_A_DIRECTORY >&2; exit 5; fi\n"
        f"mkdir -p -- {parent} || exit 4\n: > {q} || exit 6\n",
        timeout_s=20.0,
    )
    if not prepare["ok"]:
        raise _op_error(prepare, "准备写入文件")
    for offset in range(0, len(data), TRANSFER_CHUNK_BYTES):
        chunk = base64.b64encode(data[offset : offset + TRANSFER_CHUNK_BYTES]).decode("ascii")
        appended = raw_shell(
            state,
            host,
            f"printf '%s' '{chunk}' | base64 -d >> {q}",
            timeout_s=30.0,
        )
        if not appended["ok"]:
            raise _op_error(appended, "写入文件分块")
    verify = raw_shell(
        state,
        host,
        f"wc -c < {q} | tr -d ' '",
        timeout_s=15.0,
        max_output=2000,
    )
    try:
        written = int(verify["stdout"].strip() or "0")
    except ValueError:
        written = -1
    if not verify["ok"] or written != len(data):
        raise ValueError("写入校验失败：远端字节数与上传内容不一致")
    return {"host_id": host["id"], "path": target, "size": len(data), "written": written}


def make_dir(state: Any, host: dict[str, Any], path: str | None) -> dict[str, Any]:
    target = normalize_path(host, path)
    result = raw_shell(state, host, f"mkdir -p -- {_shell_quote(target)}", timeout_s=20.0)
    if not result["ok"]:
        raise _op_error(result, "创建目录")
    return {"host_id": host["id"], "path": target}


def delete_file(state: Any, host: dict[str, Any], path: str | None) -> dict[str, Any]:
    target = normalize_path(host, path)
    if target == normalize_path(host, host.get("root")) or target == "/":
        raise ValueError("refusing to delete the host root")
    q = _shell_quote(target)
    script = f"if [ -L {q} ] || [ ! -d {q} ]; then rm -f {q} || exit 7; else rmdir {q} || exit 8; fi"
    result = raw_shell(state, host, script, timeout_s=20.0)
    if not result["ok"]:
        if result["exit_code"] == 8:
            raise ValueError("目录非空或无法删除")
        raise _op_error(result, "删除")
    return {"host_id": host["id"], "path": target, "deleted": True}


def rename_file(
    state: Any, host: dict[str, Any], path: str | None, new_path: str | None
) -> dict[str, Any]:
    source = normalize_path(host, path)
    dest = normalize_path(host, new_path)
    root = normalize_path(host, host.get("root"))
    if source in {root, "/"} or dest in {root, "/"}:
        raise ValueError("root path cannot be moved")
    qs, qd = _shell_quote(source), _shell_quote(dest)
    script = (
        f"if [ ! -e {qs} ] && [ ! -L {qs} ]; then exit 11; fi\n"
        f"if [ -e {qd} ]; then exit 9; fi\n"
        f"mkdir -p -- {_shell_quote(posixpath.dirname(dest) or '/')} || exit 4\n"
        f"mv {qs} {qd} || exit 7\n"
    )
    result = raw_shell(state, host, script, timeout_s=20.0)
    if not result["ok"]:
        if result["exit_code"] == 9:
            raise ValueError("目标已存在")
        raise _op_error(result, "重命名")
    return {"host_id": host["id"], "path": source, "new_path": dest, "renamed": True}
