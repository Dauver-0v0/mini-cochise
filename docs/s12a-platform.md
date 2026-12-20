# S12A Asset Extraction and GitHub Tool Onboarding

## AssetRegistry

- SQLite store: `logs/assets.sqlite3`.
- Asset columns include `asset_id`, `engagement_id`, `host`, `ip`,
  `ports`, `services`, `technologies`, `endpoints`, `findings`,
  `evidence_ids`, `scope`, `first_seen`, `last_seen`, `source`, `tags`.
- Every distinct update is retained in `observations`; the current asset is the
  union of observed fields and prior observations remain queryable.
- API:
  - `GET /api/assets`
  - `GET /api/assets/{asset_id}`
  - `GET /api/assets/{asset_id}/graph`
- Graph nodes include the asset, related assets, findings, evidence references
  and matching KB facts. Relation edges come from the `relations` table and
  carry their own `evidence_ids`; there are no hard-coded `asset_id` edges.
- Relations currently extracted:
  - `web -> intranet` `pivots_to` from P07-P10 manifests
    (`tasks/manifest.json#P07`, ...).
  - `web -> db` `depends_on` from `lab/target.compose.yml#services.web.depends_on`.
- `findings` are extracted from accepted `verifier` events in JSONL logs and
  linked back to the task target asset with the verifier event ID. Rejected
  verifier results and raw token/proof values are not stored in findings.

## AssetExtractor

- Imports initial assets from task scopes (`tasks/manifest.json`).
- Adds seed-backed facts from `lab/target.compose.yml` and
  `lab/target/audit_api/app.py`.
- Parses nmap open-port lines, HTTP/curl responses and scoped tool output;
  raw `Server:` and `X-Powered-By:` headers are parsed in addition to JSON
  header maps.
- URLs are restricted to the task scope host/port set so documentation links in
  commands are not mistaken for assets.
- Every observation and relation carries a source reference and evidence ID.

## GitHub tool onboarding

- `POST /api/tools/from-github` accepts only normalized
  `https://github.com/<owner>/<repo>` URLs.
- Metadata comes from GitHub API (license, default branch, commit, language),
  using `GITHUB_TOKEN` when present. The client uses an explicit proxy from
  `GITHUB_PROXY` / `HTTPS_PROXY` or the Windows system proxy, and records
  metadata under `tools_cache/metadata/` so a cached repository can still be
  on-boarded when the API is rate-limited or offline.
- Clones are shallow and pinned under `tools_cache/repos/`; build outputs are
  under `tools_cache/builds/`.
- Build and healthcheck run in Docker containers with only the clone/output
  directories mounted. No Docker socket and no host user directory are mounted.
- Stages: `fetching → cloning → detecting → building → healthcheck → ready/failed`.
- `GET /api/tools/onboarding/{job_id}` returns progress, logs, elapsed time,
  manifest draft and failure reason.
- `POST /api/tools/onboarding/{job_id}/retry` starts a new onboarding job for the
  same repository.
- A passed healthcheck produces a manifest with `ready_to_enable=true`; the tool
  stays `metadata_only` until `POST /api/tools/{id}/enable` sets `status=ready`
  and `enabled=true`.
- Re-onboarding an existing repository creates a job/version-scoped manifest id
  (`owner__repo@<job-suffix>`). A failed retry never overwrites the existing
  ready/enabled manifest. Enabling the new version disables the previous
  enabled version for that repository. Registry writes use atomic replace.
- Support adapters:
  - Dockerfile / Containerfile image.
  - Go CLI binary (`go build` in `golang:1.26-alpine`).
  - Python CLI with `main.py`.
  - Node CLI with a `package.json` `bin`/`main` entry.
  - HTTP API with OpenAPI/Swagger or an explicit localhost README endpoint;
    Dockerfile or generated Python/Node/Go image; HTTP healthcheck runs with
    `--network none` and probes the discovered health endpoint.
  - Prebuilt image referenced by a no-build compose service.
- `planner_capabilities()` returns only `status=ready` and `enabled=true` tools.
  It exposes the tool name/id, capability list, entrypoint, args schema,
  timeout, network and adapter type; it never exposes repository contents or
  clone paths.

## Planner / Executor integration

- `ToolRegistry.available_tools` includes ready+enabled external tool names and
  ids. Disabled or failed external tools are rejected before execution.
- `Planner.build_messages()` includes `external_tools` schemas; `Planner.plan()`
  validates `allowed_tools` against both task manifest tools and the enabled
  external tool names.
- `Controller` passes the current `ToolRegistry.external_capabilities()` to the
  Planner. `Executor` also receives those schemas and sends external tool calls
  through `ToolRegistry.call()`.
- CLI tools execute in an ephemeral container sharing the attacker container's
  network namespace (`--network container:...`), with the built artifact/source
  and attacker workspace mounted read-only. CLI arguments with out-of-scope
  `http(s)` URLs are rejected before Docker is invoked.
- HTTP API tools start an ephemeral server container in the attacker network
  namespace, issue a request through the attacker container, and remove the
  server container afterwards.

## Frontend

- `ASSET GRID` selects an asset, shows scope/evidence/observations, and loads
  `/api/assets/{id}/graph` for the evidence-backed relation map.
- `AUTO TOOLS` exposes `+ ADD FROM GITHUB`, progress stages, onboarding logs,
  external manifests, capability tags, the enable action and a retry action for
  failed onboarding jobs.

## Validation

- `uv run pytest -q`: 156 passed, 1 skipped.
- `cd web && npm run build`: successful.
- Real ffuf: cloned at commit `8d65e0373e5f223530174e5694285af849770078`, MIT,
  `go_cli`; built in `golang:1.26-alpine`; healthcheck `ffuf -h` under
  `--network none` passed; enabled and visible to Planner.
- Real external invocation: `ToolRegistry.call("ffuf", {"arguments": ["-h"]})`
  ran the built binary in an ephemeral container and returned exit code 0.
- Adapter verification:
  - HTTP API: generated/built an OpenAPI service, healthcheck `GET /health`
    passed, and a Planner-style `GET /health` call returned 200.
  - Node CLI: generated image, `--help` healthcheck passed.
  - GitHub failure path: `octocat/Hello-World` metadata/clone worked, adapter
    `unknown` became `needs_adapter` with a retained reason.
- Tests cover failed re-onboarding preserving a ready tool, version enable
  switching, metadata cache fallback, retry endpoint, asset relation evidence,
  findings, curl header parsing, HTTP/Node/prebuilt detection, external tool
  visibility and execution, scope rejection and Planner/Executor integration.
