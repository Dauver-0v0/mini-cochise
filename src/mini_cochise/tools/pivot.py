"""Session-scoped SSH SOCKS pivot helpers (0.6.3, B-class network layer).

The actual ssh/sshpass/socat processes live inside the per-session attacker
container.  ``PIVOT_HELPER_SCRIPT`` is a dependency-free Python 3 helper that
the host-side ``ToolRegistry`` executes via ``docker exec``; it starts ssh
detached from the exec, waits for the loopback SOCKS listener, persists a
pid/config record under ``/tmp/mc-pivot`` and reports failures as JSON.

Keeping the script here (instead of in the attacker image) means albums already
built before 0.6.3 only need the small packages listed in
``lab/attacker/Dockerfile`` rebuilt; no image-side code copy is required.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any, Sequence

PIVOT_TOOL_NAMES = ("pivot_open", "pivot_close", "pivot_status")

PIVOT_STATE_DIR = "/tmp/mc-pivot"
DEFAULT_PIVOT_SOCKS_PORT = 1080
PIVOT_READY_TIMEOUT_S = 10.0
PIVOT_EXEC_TIMEOUT_S = 25.0
PIVOT_CLOSE_TIMEOUT_S = 15.0
_MAX_PASSWORD_CHARS = 1024

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._@+-]{0,127}$")


@dataclass(frozen=True)
class PivotRecord:
    """In-memory record of one pivot owned by a ToolRegistry."""

    pivot_id: str
    host: str
    port: int
    username: str
    socks_port: int
    pid: int
    container: str
    proxychains_config: str = ""

    @property
    def socks_url(self) -> str:
        return f"socks5h://127.0.0.1:{self.socks_port}"

    def public(self) -> dict[str, Any]:
        return {
            "pivot_id": self.pivot_id,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "socks_port": self.socks_port,
            "socks_url": self.socks_url,
            "status": "ready",
            "pid": self.pid,
            "transport": "ssh-socks5",
            "proxychains_config": self.proxychains_config,
        }


def validate_pivot_host(host: object) -> tuple[str | None, str | None]:
    """Return ``(normalized_host, error)``; IPv6 literals are rejected."""

    if not isinstance(host, str):
        return None, "host must be a string"
    cleaned = host.strip().lower()
    if not cleaned:
        return None, "host must be a non-empty string"
    try:
        address = ipaddress.ip_address(cleaned)
    except ValueError:
        address = None
    if address is not None:
        if address.version != 4:
            return (
                None,
                "IPv6 SSH targets are not supported by the HTTP CONNECT pivot "
                "connector; use an IPv4 address or hostname",
            )
        return str(address), None
    if not _HOSTNAME_RE.fullmatch(cleaned):
        return None, "host must be an IPv4 address or a valid hostname"
    return cleaned, None


def validate_pivot_username(username: object) -> str | None:
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username):
        return (
            "username must start with an alphanumeric character, '.', or '_' "
            "and contain only letters, digits, '.', '_', '@', '+', '-'"
        )
    return None


def validate_pivot_password(password: object) -> str | None:
    if not isinstance(password, str):
        return "password must be a string"
    if "\x00" in password:
        return "password must not contain NUL bytes"
    if len(password) > _MAX_PASSWORD_CHARS:
        return f"password must be at most {_MAX_PASSWORD_CHARS} characters"
    return None


def validate_pivot_port(value: object, *, name: str, minimum: int = 1) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return f"{name} must be an integer"
    if not minimum <= value <= 65535:
        return f"{name} must be between {minimum} and 65535"
    return None


def sanitize_pivot_text(text: object, password: str = "") -> str:
    """Remove any accidental echo of the SSH password from pivot output."""

    cleaned = str(text or "")
    if password:
        cleaned = cleaned.replace(password, "[REDACTED]")
    return cleaned


_PIVOT_TOOL_SPECS: dict[str, dict[str, Any]] = {
    "pivot_open": {
        "name": "pivot_open",
        "id": "pivot_open",
        "kind": "network-pivot",
        "description": (
            "在自定义红队会话的 attacker 容器内，经会话 HTTP egress-proxy (CONNECT) "
            "用授权 SSH 账号建立 OpenSSH 动态 SOCKS5 转发（仅绑定 127.0.0.1）。"
            "host:port 必须位于任务 scope；密码只写入进程环境，不记录、不回显。"
            "成功后返回 pivot_id 与 socks_url，可用于 http_request(pivot_id=...) 或 "
            "run_shell 中的 curl --socks5-hostname / nmap --proxies / proxychains4。"
        ),
        "capabilities": ["network-pivot", "ssh-socks5", "lateral-movement"],
        "args_schema": {
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": "scope 内的 SSH 目标 IPv4 地址或主机名",
                },
                "username": {"type": "string", "description": "SSH 登录用户名"},
                "password": {
                    "type": "string",
                    "default": "",
                    "writeOnly": True,
                    "description": "SSH 密码（敏感；只在进程环境中使用，不回显、不写日志）",
                },
                "port": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 65535,
                    "default": 22,
                    "description": "SSH 端口（必须是 scope 内允许的端口）",
                },
                "socks_port": {
                    "type": "integer",
                    "minimum": 1024,
                    "maximum": 65535,
                    "default": 1080,
                    "description": "容器回环 SOCKS 监听起始端口；被占用时自动顺延",
                },
            },
            "required": ["host", "username"],
            "additionalProperties": False,
        },
    },
    "pivot_close": {
        "name": "pivot_close",
        "id": "pivot_close",
        "kind": "network-pivot",
        "description": (
            "关闭本会话已打开的 SSH SOCKS pivot，确认进程组与本地监听端口均已释放并清理状态文件。"
            "pivot_id 省略时仅当只有一个已打开 pivot 才关闭；任务收尾前应显式调用。"
        ),
        "capabilities": ["network-pivot", "cleanup"],
        "args_schema": {
            "type": "object",
            "properties": {
                "pivot_id": {
                    "type": "string",
                    "default": "",
                    "description": "pivot_open 返回的 pivot_id；省略时要求当前只有一个 pivot",
                }
            },
            "additionalProperties": False,
        },
    },
    "pivot_status": {
        "name": "pivot_status",
        "id": "pivot_status",
        "kind": "network-pivot",
        "description": (
            "查询本会话已打开的 pivot 是否仍存活、SOCKS 端口是否就绪；已退出的记录会被移除。"
        ),
        "capabilities": ["network-pivot", "status"],
        "args_schema": {
            "type": "object",
            "properties": {
                "pivot_id": {
                    "type": "string",
                    "default": "",
                    "description": "可选：只查询指定 pivot；省略时列出全部",
                }
            },
            "additionalProperties": False,
        },
    },
}


def pivot_tool_spec(name: str) -> dict[str, Any]:
    """Return a deep copy of the public capability spec for a pivot tool."""

    import json

    return json.loads(json.dumps(_PIVOT_TOOL_SPECS[name], ensure_ascii=False))


# ---------------------------------------------------------------------------
# Container-side helper executed with: python3 -c <script> <mode> <args...>
# ---------------------------------------------------------------------------
PIVOT_HELPER_SCRIPT = r'''
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

STATE_DIR = "/tmp/mc-pivot"
DEFAULT_PROXY = "http://egress-proxy:3128"


def emit(payload, code=0):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    raise SystemExit(code)


def redact(text):
    cleaned = str(text or "")
    secret = os.environ.get("SSHPASS") or ""
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def safe_tail(path, limit=900):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return redact(handle.read()[-limit:].strip())
    except OSError:
        return ""


def port_free(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def port_open(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.4)
    try:
        sock.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def proc_groups():
    """Map pgid -> live (non-zombie) pids; /proc scanning tolerates no ps/procps."""
    members = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return members
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open("/proc/" + name + "/stat", "r", encoding="utf-8", errors="replace") as handle:
                data = handle.read()
            close = data.rfind(")")
            fields = data[close + 2:].split()
            state = fields[0]
            pgrp = int(fields[2])
            if state == "Z":
                continue
            members.setdefault(pgrp, []).append(int(name))
        except (OSError, IndexError, ValueError):
            continue
    return members


def group_alive(pid):
    return bool(proc_groups().get(pid))


def group_has_ssh(pid):
    for member in proc_groups().get(pid, []):
        try:
            with open("/proc/%d/cmdline" % member, "rb") as handle:
                raw = handle.read().replace(b"\x00", b" ")
        except OSError:
            continue
        if b"ssh" in raw or b"socat" in raw:
            return True
    return False


def kill_group(pid, grace=2.0):
    if not group_alive(pid):
        return
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and group_alive(pid):
        time.sleep(0.1)
    if group_alive(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and group_alive(pid):
            time.sleep(0.1)


def parse_proxy():
    raw = (os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or DEFAULT_PROXY).strip()
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parsed = urlsplit(raw)
        host = parsed.hostname or ""
        port = int(parsed.port or 3128)
    except ValueError:
        host, port = "", 0
    if not host or not re.fullmatch(r"[A-Za-z0-9._-]+", host) or not (1 <= port <= 65535):
        emit({"ok": False, "error": "invalid container HTTP_PROXY for pivot: expected http://host:port"}, 2)
    return host, port


def unlink_state(pivot_id):
    for suffix in (".pid", ".log", ".proxychains.conf"):
        try:
            os.unlink(os.path.join(STATE_DIR, pivot_id + suffix))
        except OSError:
            pass


def cmd_open(argv):
    if len(argv) != 7:
        emit({"ok": False, "error": "pivot helper: invalid open arguments"}, 2)
    host, port_s, username, socks_s, pivot_id, ready_s, auth_mode = argv
    port = int(port_s)
    socks_base = int(socks_s)
    ready_timeout = float(ready_s)
    pivot_id = os.path.basename(pivot_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pivot_id):
        emit({"ok": False, "error": "pivot helper: invalid pivot id"}, 2)

    proxy_host, proxy_port = parse_proxy()
    missing = [name for name in ("ssh", "socat") if shutil.which(name) is None]
    if auth_mode == "password" and shutil.which("sshpass") is None:
        missing.append("sshpass")
    if missing:
        emit({
            "ok": False,
            "error": "attacker image is missing pivot binaries: " + ", ".join(missing)
            + " (rebuild mini-cochise-attacker:local from the updated lab/attacker/Dockerfile)",
        }, 2)

    os.makedirs(STATE_DIR, exist_ok=True)
    try:
        os.chmod(STATE_DIR, 0o700)
    except OSError:
        pass

    chosen = None
    for candidate in range(socks_base, min(65535, socks_base + 49) + 1):
        if port_free(candidate):
            chosen = candidate
            break
    if chosen is None:
        emit({"ok": False, "error": "no free loopback port for SOCKS near %d" % socks_base}, 3)

    proxy_command = "socat - PROXY:%s:%s:%d,proxyport=%d" % (proxy_host, host, port, proxy_port)
    log_path = os.path.join(STATE_DIR, pivot_id + ".log")
    pid_path = os.path.join(STATE_DIR, pivot_id + ".pid")
    proxy_config = os.path.join(STATE_DIR, pivot_id + ".proxychains.conf")

    ssh_cmd = [
        "ssh", "-N", "-D", "127.0.0.1:%d" % chosen,
        "-p", str(port), "-l", username,
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-o", "TCPKeepAlive=yes",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-o", "ProxyCommand=" + proxy_command,
    ]
    if auth_mode == "password":
        ssh_cmd += [
            "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "NumberOfPasswordPrompts=1",
            "-o", "BatchMode=no",
        ]
        ssh_cmd = ["sshpass", "-e"] + ssh_cmd
    else:
        ssh_cmd += ["-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey"]
    ssh_cmd.append(host)

    try:
        log_handle = open(log_path, "wb")
    except OSError as exc:
        emit({"ok": False, "error": "cannot open pivot log: %s" % exc}, 3)
    try:
        proc = subprocess.Popen(
            ssh_cmd,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        log_handle.close()
        emit({"ok": False, "error": "failed to start ssh: %s" % exc}, 3)
    finally:
        log_handle.close()

    deadline = time.monotonic() + max(1.0, ready_timeout)
    ready = False
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            tail = safe_tail(log_path)
            unlink_state(pivot_id)
            emit({
                "ok": False,
                "error": "ssh exited with code %d before SOCKS was ready%s" % (code, (": " + tail) if tail else ""),
            }, 4)
        if port_open(chosen):
            time.sleep(0.12)
            if proc.poll() is None:
                ready = True
                break
        time.sleep(0.15)

    if not ready:
        kill_group(proc.pid)
        try:
            proc.poll()
        except Exception:
            pass
        tail = safe_tail(log_path)
        unlink_state(pivot_id)
        emit({
            "ok": False,
            "error": "SOCKS listener 127.0.0.1:%d not ready within %.1fs%s"
            % (chosen, ready_timeout, (": " + tail) if tail else ""),
        }, 5)

    try:
        with open(pid_path, "w", encoding="utf-8") as handle:
            handle.write(str(proc.pid))
        with open(proxy_config, "w", encoding="utf-8") as handle:
            handle.write("# generated by mini-cochise pivot_open %s\n" % pivot_id)
            handle.write("strict_chain\nproxy_dns\ntcp_read_time_out 15000\ntcp_connect_time_out 8000\n[ProxyList]\nsocks5 127.0.0.1 %d\n" % chosen)
    except OSError as exc:
        kill_group(proc.pid)
        unlink_state(pivot_id)
        emit({"ok": False, "error": "failed to persist pivot state: %s" % exc}, 6)

    emit({
        "ok": True,
        "pid": proc.pid,
        "socks_port": chosen,
        "log_path": log_path,
        "pid_path": pid_path,
        "proxychains_config": proxy_config,
    })


def cmd_close(argv):
    if len(argv) != 3:
        emit({"ok": False, "error": "pivot helper: invalid close arguments"}, 2)
    pid = int(argv[0])
    port = int(argv[1])
    pivot_id = os.path.basename(argv[2])
    if pid <= 1 or not (1 <= port <= 65535):
        emit({"ok": False, "error": "pivot helper: invalid close target"}, 2)
    if not (group_alive(pid) and group_has_ssh(pid)):
        unlink_state(pivot_id)
        emit({"ok": True, "stopped": False, "already_stopped": True, "port_open": port_open(port)})
    kill_group(pid, grace=3.0)
    still_alive = group_alive(pid)
    still_open = port_open(port)
    if still_alive or still_open:
        emit({
            "ok": False,
            "stopped": not still_alive,
            "already_stopped": False,
            "port_open": still_open,
            "error": "pivot process or SOCKS port is still alive after SIGKILL",
        }, 7)
    unlink_state(pivot_id)
    emit({"ok": True, "stopped": True, "already_stopped": False, "port_open": False})


def cmd_status(argv):
    if len(argv) != 2:
        emit({"ok": False, "error": "pivot helper: invalid status arguments"}, 2)
    pid = int(argv[0])
    port = int(argv[1])
    alive = group_alive(pid) and group_has_ssh(pid)
    emit({"ok": True, "running": bool(alive), "port_open": port_open(port) if alive else False})


try:
    if len(sys.argv) < 2:
        emit({"ok": False, "error": "pivot helper: missing mode"}, 2)
    mode = sys.argv[1]
    if mode == "open":
        cmd_open(sys.argv[2:])
    elif mode == "close":
        cmd_close(sys.argv[2:])
    elif mode == "status":
        cmd_status(sys.argv[2:])
    else:
        emit({"ok": False, "error": "pivot helper: unknown mode"}, 2)
except SystemExit:
    raise
except Exception as exc:
    emit({"ok": False, "error": "pivot helper failed: %s: %s" % (type(exc).__name__, redact(str(exc)))}, 9)
'''


def helper_argv(mode: str, *args: str) -> list[str]:
    """argv fragment for ``python3 -c SCRIPT mode ...`` inside the container."""

    return ["python3", "-c", PIVOT_HELPER_SCRIPT, mode, *[str(arg) for arg in args]]


def pivot_names_used(tool: str, args: dict[str, Any] | None) -> Sequence[str]:
    return (tool,)
