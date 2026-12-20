# S11 API & Session Workspace

## Run

Terminal 1 (API):

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv run python -m mini_cochise.cli serve --host 127.0.0.1 --port 8000
```

Terminal 2 (frontend):

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise\web"
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8000` in both `dev` and `preview`.

## Session API

- `POST /api/sessions` body `{ "task_id": "P01", "mode": "mock" | "live" }`
- `GET /api/sessions`
- `GET /api/sessions/{id}`
- `GET /api/sessions/{id}/events` (SSE; replays history on connect/reconnect)
- `POST /api/sessions/{id}/stop`
- `POST /api/sessions/{id}/retry` (creates a new session with the same task/mode)
- `GET /api/tools`, `/api/artifacts`, `/api/failures`, `/api/knowledge`,
  `/api/settings`, `/api/health`

Mock sessions run a deterministic in-process event script and never call the
LLM or the target. Live sessions run the existing B2 controller with the
configured LLM/tool environment. Each session writes
`logs/sessions/<session_id>.jsonl`.

SSE frames use the existing event JSON schema:

```text
id: E4
data: {"id":"E4","event":"tool_call",...}
```

The SSE endpoint subscribes to the session's event logger in memory, replays
history when a browser refreshes/reconnects, and does not use polling.

## Workspace

- Central graph: `PLAN → EXECUTE → VERIFY → RESULT` with
  pending/running/verified/failed states.
- Left inspector: input, tool args/results, observations, evidence IDs.
- Right stream: Planner, Executor, tool calls/results, verifier, KB, LLM and
  compaction events.
- Top actions: STOP, RETRY, HUB; final result strip when terminal.
- Empty/error states for unknown sessions, missing events, and API offline.

The Hub exposes a `MOCK / LIVE` mode switch. Mock mode is the default for the
first UI flow; live mode uses the server's configured model/key.
