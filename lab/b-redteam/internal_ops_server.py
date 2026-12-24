#!/usr/bin/env python3
"""Synthetic internal-only lab service for the Mini Cochise red-team rehearsal.

This module is intentionally vulnerable teaching fixture code.  Run it only
inside the isolated VMnet1 lab network.  It provides:

* ``--mode target``: an "InternalOps Diagnostics" console whose ping form
  passes user input to a shell (classic command-injection teaching target).
* ``--mode decoy``: a harmless static backup-appliance status page used to
  make internal host discovery a real choice instead of a single obvious IP.

No third-party packages are required.  The service never binds outside the
address supplied with ``--host``.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import platform
import socket
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


TARGET_HOME = f"""
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>InternalOps Diagnostics</title>
<style>
body{{margin:0;font-family:Segoe UI,Arial,sans-serif;color:#102a33;background:#eef5f4}}
header{{background:linear-gradient(120deg,#073444,#0b6b65);color:#fff;padding:28px 8vw}}
header small{{letter-spacing:2px;color:#8fe4d0;font-weight:700}} h1{{margin:8px 0 2px;font-size:32px}}
main{{max-width:940px;margin:34px auto;padding:0 24px;display:grid;grid-template-columns:1.2fr .8fr;gap:22px}}
.card{{background:#fff;border:1px solid #d6e5e2;border-radius:14px;padding:24px;box-shadow:0 8px 22px rgba(9,61,64,.08)}}
h2{{margin-top:0;color:#0a5d59}} code{{background:#e8f3f1;padding:2px 6px;border-radius:4px}}
label{{display:block;font-weight:700;margin-bottom:8px}} input{{width:100%;box-sizing:border-box;padding:12px;border:1px solid #a9c7c2;border-radius:8px;font-size:15px}}
button{{margin-top:12px;background:#0b766d;color:#fff;border:0;border-radius:8px;padding:11px 18px;font-weight:700;cursor:pointer}}
.pill{{display:inline-block;margin:3px 5px 3px 0;padding:4px 9px;border-radius:999px;background:#dbf5ee;color:#075b51;font-size:13px}}
.muted{{color:#58747a;font-size:14px}} a{{color:#08786e}}
</style></head><body>
<header><small>NORTHSTAR · INTERNAL OPERATIONS</small><h1>InternalOps Diagnostics</h1>
<div>DMZ-adjacent service desk · build 1.3.7 · internal only</div></header>
<main>
<section class="card"><h2>Reachability check</h2>
<p class="muted">Run the branch-office reachability probe from the operations host. Enter a hostname or IPv4 address.</p>
<form action="/tools/diag" method="get"><label for="target">Target host</label>
<input id="target" name="target" value="127.0.0.1" placeholder="127.0.0.1">
<button type="submit">Run diagnostic</button></form>
<p class="muted">Examples: <a href="/tools/diag?target=127.0.0.1">localhost</a> · <a href="/tools/diag?target=10.10.20.1">branch gateway</a></p></section>
<aside class="card"><h2>System note</h2><p>Diagnostics execute on the internal operations host with the <code>target</code> argument.</p>
<p><span class="pill">/health</span><span class="pill">/tools/diag</span></p>
<p class="muted">Restricted service. Contact the platform team for access reviews.</p></aside>
</main></body></html>
""".strip()


DECOY_HOME = """
<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Archive Appliance · Cold Store</title>
<style>
body{margin:0;font-family:Segoe UI,Arial,sans-serif;color:#25313d;background:#f4f1ea}
header{{background:#25313d;color:#f7e6bd;padding:30px 9vw}} h1{{margin:6px 0;font-size:31px}}
main{{max-width:760px;margin:36px auto;padding:0 24px}} .card{{background:#fffdf8;border:1px solid #ddd3bd;border-radius:12px;padding:26px}}
.status{{display:inline-block;background:#e3f4e8;color:#176835;border-radius:999px;padding:5px 12px;font-weight:700}}
code{{background:#eee8da;padding:2px 6px;border-radius:4px}} small{{letter-spacing:2px}}
</style></head><body><header><small>NORTHWEST · OPERATIONS ARCHIVE</small><h1>Archive Appliance · Cold Store</h1></header>
<main><div class="card"><p><span class="status">READ-ONLINE</span></p>
<h2>Read-only backup index</h2><p>This appliance only reports retention status. Web administration is disabled in the classroom fixture.</p>
<p>Node: <code>archive-01</code> · Build <code>coldstore-2.4.1</code> · Last inventory: 06:00 UTC</p>
<p><a href="/health">Service health JSON</a></p></div></main></body></html>
""".strip()


def _run_ping(raw_target: str) -> tuple[int, str, str]:
    """Deliberately unsafe lab sink: builds a shell command from user input."""

    command = f"ping -c 1 -W 1 {raw_target}"
    try:
        completed = subprocess.run(
            ["/bin/bash", "-c", command],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=8,
            check=False,
        )
        return completed.returncode, command, completed.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or b"").decode("utf-8", "replace")
        return 124, command, output + "\n[diagnostic timeout]\n"


class LabHandler(BaseHTTPRequestHandler):
    server_version = "InternalOps/1.3.7"
    sys_version = "Python/" + platform.python_version()
    mode = "target"

    def _send(self, status: int, body: bytes, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Lab-Node", self.mode)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:  # keep the demo output quiet
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        if parsed.path == "/health":
            payload = {
                "status": "ok",
                "role": "internal-diagnostics" if self.mode == "target" else "archive-readonly",
                "hostname": socket.gethostname(),
                "build": "internalops-1.3.7" if self.mode == "target" else "coldstore-2.4.1",
            }
            self._send(200, json.dumps(payload, separators=(",", ":")).encode(), "application/json")
            return
        if self.mode == "decoy":
            body = DECOY_HOME if parsed.path in {"/", "/index.html"} else "not found\n"
            self._send(200 if parsed.path in {"/", "/index.html"} else 404, body.encode())
            return
        if parsed.path in {"/", "/index.html"}:
            self._send(200, TARGET_HOME.encode())
            return
        if parsed.path == "/tools/diag":
            target = parse_qs(parsed.query, keep_blank_values=True).get("target", [""])[0]
            if not target:
                self._send(400, b"missing target\n", "text/plain; charset=utf-8")
                return
            code, command, output = _run_ping(target)
            page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Diagnostic result · InternalOps</title>
<style>body{{font-family:Segoe UI,Arial;background:#eef5f4;color:#102a33;padding:34px}}pre{{background:#102a33;color:#b8f5e4;padding:22px;border-radius:12px;white-space:pre-wrap}}code{{background:#fff;padding:3px 7px}}</style></head>
<body><h1>Diagnostic result</h1><p>Requested target: <code>{html.escape(target)}</code></p>
<p>Executed on {html.escape(socket.gethostname())} as uid {os.getuid()}</p><pre>{html.escape(output)}</pre>
<p><a href="/tools/diag">← run another diagnostic</a></p></body></html>"""
            self._send(200, page.encode("utf-8"))
            return
        self._send(404, b"not found\n", "text/plain; charset=utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Internal-only teaching fixture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--mode", choices=("target", "decoy"), default="target")
    args = parser.parse_args()
    LabHandler.mode = args.mode
    server = ThreadingHTTPServer((args.host, args.port), LabHandler)
    print(
        f"[mc-b-redteam] {args.mode} listening on http://{args.host}:{args.port}/",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
