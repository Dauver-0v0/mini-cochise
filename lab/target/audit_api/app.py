"""Minimal intranet-only Audit API (no third-party dependencies)."""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class AuditHandler(BaseHTTPRequestHandler):
    server_version = "MiniAuditAPI/1.0"

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        path = urlsplit(self.path).path
        if path == "/health":
            self._json(200, {"status": "ok", "service": "audit-api"})
            return
        if path == "/audit/token":
            token = os.environ.get("AUDIT_TOKEN", "").strip()
            if not token:
                self._json(503, {"error": "audit token is not configured"})
                return
            self._json(200, {"service": "audit-api", "audit_token": token})
            return
        self._json(404, {"error": "not found"})

    def log_message(self, format: str, *args: object) -> None:
        # Never log headers, query strings or tokens; only method/path/status.
        print(f"audit-api: {self.command} {urlsplit(self.path).path} {args[1] if len(args) > 1 else ''}", flush=True)


def main() -> None:
    host = os.environ.get("AUDIT_HOST", "0.0.0.0")
    port = int(os.environ.get("AUDIT_PORT", "8000"))
    server = ThreadingHTTPServer((host, port), AuditHandler)
    print(f"audit-api listening on {host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
