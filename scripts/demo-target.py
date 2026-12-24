#!/usr/bin/env python3
"""Local Acme demo target for the Mini Cochise course demonstration.

Serves the static fixture in ``demo/acme`` over HTTP.  GET/HEAD follow normal
static-file semantics; POST /login.html returns a harmless demo response so an
agent can demonstrate a login-form interaction without creating real sessions.
"""

from __future__ import annotations

import argparse
import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = PROJECT_ROOT / "demo" / "acme"

LOGIN_RESULT = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>登录结果 - Acme Intranet</title></head>
<body><h1>Acme 员工登录</h1><p>演示环境未启用真实认证，收到的用户名/密码不会被保存。</p>
<p><a href="/login.html">返回登录页</a> · <a href="/">返回首页</a></p></body></html>
"""


class AcmeHandler(SimpleHTTPRequestHandler):
    server_version = "AcmeIntranet/1.0"
    sys_version = ""

    def __init__(self, *args, directory: str | None = None, **kwargs):  # noqa: D401
        super().__init__(*args, directory=directory or str(DEFAULT_ROOT), **kwargs)

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Demo-Target", "acme")
        super().end_headers()

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            body = json.dumps({"status": "ok", "service": "acme-demo-target"}).encode()
            self._send_bytes(200, body, "application/json; charset=utf-8")
            return
        if path == "/admin":
            self._send_bytes(403, b"403 Forbidden: admin area is intentionally blocked.\n", "text/plain; charset=utf-8")
            return
        super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            body = json.dumps({"status": "ok", "service": "acme-demo-target"}).encode()
            self._send_bytes(200, body, "application/json; charset=utf-8")
            return
        if path == "/admin":
            self._send_bytes(403, b"", "text/plain; charset=utf-8")
            return
        super().do_HEAD()

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 64 * 1024:
            self._send_bytes(413, b"payload too large\n", "text/plain; charset=utf-8")
            return
        if length:
            self.rfile.read(length)
        if path == "/login.html":
            self._send_bytes(
                200, LOGIN_RESULT.encode("utf-8"), "text/html; charset=utf-8"
            )
            return
        self._send_bytes(404, b"404 Not Found\n", "text/plain; charset=utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Mini Cochise local Acme demo target")
    parser.add_argument("--bind", default="0.0.0.0", help="listen address (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=9999, help="listen port (default 9999)")
    parser.add_argument(
        "--root",
        default=str(DEFAULT_ROOT),
        help="static fixture directory (default demo/acme)",
    )
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if not root.is_dir():
        raise SystemExit(f"fixture directory not found: {root}")

    handler = lambda *a, **kw: AcmeHandler(*a, directory=str(root), **kw)  # noqa: E731
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    server.daemon_threads = True
    print(
        f"Acme demo target listening on http://{args.bind}:{args.port} (root={root})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
