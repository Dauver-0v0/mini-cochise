"""S12A GitHub tool onboarding in isolated containers."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import yaml
from pydantic import Field

from .lab import PROJECT_ROOT
from .models import StrictModel

ToolStatus = Literal[
    "metadata_only", "building", "ready", "needs_adapter", "failed"
]
JobStatus = Literal["queued", "running", "completed", "failed"]
AdapterType = Literal[
    "dockerfile",
    "go_cli",
    "python_cli",
    "node_cli",
    "http_api",
    "prebuilt_image",
    "unknown",
]
STAGES = ("fetching", "cloning", "detecting", "building", "healthcheck", "ready", "failed")

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_DOCKER_ENTRY = re.compile(r"^\s*(?:ENTRYPOINT|CMD)\s+(.+?)\s*$", re.I)


class ToolManifest(StrictModel):
    id: str
    name: str
    repo_url: str
    commit: str
    license: str
    adapter_type: AdapterType
    capabilities: list[str] = Field(default_factory=list)
    entrypoint: str = ""
    args_schema: dict[str, Any] = Field(default_factory=dict)
    healthcheck: str = ""
    network: str = "none"
    timeout_s: int = Field(default=30, ge=1)
    status: ToolStatus = "metadata_only"
    enabled: bool = False
    healthcheck_passed: bool = False
    ready_to_enable: bool = False
    error: str = ""
    clone_path: str = ""
    language: str = ""
    default_branch: str = ""
    healthcheck_output: str = ""
    log_path: str = ""
    runtime_image: str = ""
    artifact_path: str = ""
    http_port: int = 0
    http_health_path: str = ""


class OnboardingJob(StrictModel):
    id: str
    repo_url: str
    owner: str = ""
    repo: str = ""
    status: JobStatus = "queued"
    stage: str = "queued"
    progress: int = Field(default=0, ge=0, le=100)
    elapsed_s: float = 0.0
    logs: list[str] = Field(default_factory=list)
    error: str = ""
    manifest: ToolManifest | None = None
    tool_id: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


def parse_github_url(repo_url: str) -> tuple[str, str, str]:
    """Validate and normalize a public GitHub repository URL."""

    value = repo_url.strip()
    if not value:
        raise ValueError("repo_url is empty")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("repo_url must be https://github.com/<owner>/<repo>")
    if parsed.query or parsed.fragment:
        raise ValueError("repo_url must not contain query or fragment")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        raise ValueError("repo_url must be https://github.com/<owner>/<repo>")
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _OWNER_RE.fullmatch(owner) or not _REPO_RE.fullmatch(repo):
        raise ValueError("repo_url contains an invalid owner or repository name")
    if owner == "." or owner == ".." or repo in {".", ".."}:
        raise ValueError("repo_url contains an invalid owner or repository name")
    normalized = f"https://github.com/{owner}/{repo}"
    return normalized, owner, repo


_OPENAPI_FILES = (
    "openapi.yaml",
    "openapi.yml",
    "openapi.json",
    "swagger.yaml",
    "swagger.yml",
    "swagger.json",
)
_README_FILES = ("README.md", "README.rst", "README.txt")
_LOCAL_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1)(?::(\d{1,5}))?(/[^\s)\]\"'`<>]*)?",
    re.I,
)
_HTTP_LINE_HINT = re.compile(
    r"\b(?:curl|wget|get|post|put|delete|patch|endpoint|health|swagger|openapi|listening|running|server|api)\b",
    re.I,
)


def _readme_text(repo_dir: Path) -> str:
    for name in _README_FILES:
        path = repo_dir / name
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8", errors="ignore")[:200_000]
            except OSError:
                return ""
    return ""


def _openapi_document(repo_dir: Path) -> dict[str, Any] | None:
    for name in _OPENAPI_FILES:
        path = repo_dir / name
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="ignore")
            data = yaml.safe_load(raw) if name.endswith((".yaml", ".yml")) else json.loads(raw)
        except (OSError, json.JSONDecodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            return data
    return None


def _exposed_ports(repo_dir: Path) -> list[int]:
    for name in ("Dockerfile", "Containerfile"):
        path = repo_dir / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        ports: list[int] = []
        for match in re.finditer(r"(?im)^\s*EXPOSE\s+(.+)$", text):
            for token in match.group(1).split():
                value = token.split("/", 1)[0]
                if value.isdigit():
                    port = int(value)
                    if 1 <= port <= 65535 and port not in ports:
                        ports.append(port)
        if ports:
            return ports
    return []


def _readme_http_endpoint(repo_dir: Path) -> tuple[int, str] | None:
    text = _readme_text(repo_dir)
    for line in text.splitlines():
        if "proxy" in line.lower() or "socks" in line.lower():
            continue
        match = _LOCAL_URL_RE.search(line)
        if not match or not _HTTP_LINE_HINT.search(line):
            continue
        port = int(match.group(1)) if match.group(1) else 8000
        path = match.group(2) or "/"
        path = path.split("?", 1)[0].split("#", 1)[0] or "/"
        return port, path
    return None


def _http_api_spec(repo_dir: Path) -> tuple[int, str] | None:
    openapi = _openapi_document(repo_dir)
    if openapi is not None:
        port = 0
        servers = openapi.get("servers")
        if isinstance(servers, list):
            for server in servers:
                if not isinstance(server, dict):
                    continue
                try:
                    parsed = urlsplit(str(server.get("url") or ""))
                    if parsed.port:
                        port = int(parsed.port)
                        break
                except ValueError:
                    continue
        if not port:
            exposed = _exposed_ports(repo_dir)
            port = exposed[0] if exposed else 8000
        paths = openapi.get("paths")
        candidates: list[str] = []
        if isinstance(paths, dict):
            for path, item in paths.items():
                if not isinstance(item, dict):
                    continue
                if any(method in item for method in ("get", "head")):
                    candidates.append(str(path))
        ordered = sorted(
            candidates,
            key=lambda value: (
                0
                if value.lower() in {"/health", "/healthz", "/ping", "/status", "/"}
                else 1,
                len(value),
            ),
        )
        path = ordered[0] if ordered else "/"
        return port, path
    readme = _readme_http_endpoint(repo_dir)
    if readme is not None:
        return readme
    return None


def _node_entry(repo_dir: Path) -> str:
    package_path = repo_dir / "package.json"
    if not package_path.is_file():
        return ""
    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        package = {}
    if not isinstance(package, dict):
        package = {}
    binary = package.get("bin")
    if isinstance(binary, str) and binary.strip():
        return binary.strip()
    if isinstance(binary, dict):
        for value in binary.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
    main = package.get("main")
    if isinstance(main, str) and main.strip():
        return main.strip()
    for candidate in ("index.js", "cli.js", "src/index.js", "bin/cli.js"):
        if (repo_dir / candidate).is_file():
            return candidate
    return ""


def _preflight_issue(repo_dir: Path, adapter: AdapterType) -> str:
    if adapter == "unknown":
        return "repository type is not recognized"
    if adapter == "python_cli" and not (repo_dir / "main.py").is_file():
        return "python_cli requires main.py"
    if adapter == "node_cli" and not _node_entry(repo_dir):
        return "node_cli requires a package.json bin/main entry"
    if adapter == "http_api":
        has_image = bool(
            (repo_dir / "Dockerfile").is_file()
            or (repo_dir / "Containerfile").is_file()
            or _compose_prebuilt_image(repo_dir)
        )
        if not has_image and _dockerfile_for_http(repo_dir, 8000) is None:
            return "http_api has no Dockerfile, prebuilt image, or recognized server entry"
    if adapter == "prebuilt_image" and not _compose_prebuilt_image(repo_dir):
        return "prebuilt image is not declared in compose"
    return ""


def _compose_prebuilt_image(repo_dir: Path) -> str:
    for name in (
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    ):
        path = repo_dir / name
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, yaml.YAMLError):
            continue
        services = data.get("services") if isinstance(data, dict) else None
        if not isinstance(services, dict):
            continue
        for service in services.values():
            if not isinstance(service, dict) or service.get("build"):
                continue
            image = str(service.get("image") or "").strip()
            if image:
                return image
    return ""


def detect_repo_type(repo_dir: Path) -> AdapterType:
    names = {path.name for path in repo_dir.iterdir()}
    if _http_api_spec(repo_dir) is not None:
        return "http_api"
    if "Dockerfile" in names or "Containerfile" in names:
        return "dockerfile"
    if "go.mod" in names:
        return "go_cli"
    if "package.json" in names:
        return "node_cli"
    if (
        "pyproject.toml" in names
        or "setup.py" in names
        or "requirements.txt" in names
        or "main.py" in names
    ):
        return "python_cli"
    if _compose_prebuilt_image(repo_dir):
        return "prebuilt_image"
    return "unknown"


def _capabilities_for(repo_dir: Path, repo: str, adapter: AdapterType) -> list[str]:
    caps: list[str] = []
    if adapter in {"go_cli", "python_cli", "node_cli", "dockerfile"}:
        caps.append("cli")
    if adapter == "http_api":
        caps.append("http-api")
    readme = ""
    for name in ("README.md", "README.rst", "README.txt"):
        path = repo_dir / name
        if path.is_file():
            try:
                readme = path.read_text(encoding="utf-8", errors="ignore")[:200_000].lower()
            except OSError:
                readme = ""
            break
    haystack = f"{repo.lower()} {readme}"
    for token, capability in (
        ("fuzz", "web-fuzzing"),
        ("scan", "scanning"),
        ("http", "http"),
        ("proxy", "proxy"),
    ):
        if token in haystack and capability not in caps:
            caps.append(capability)
    return caps


def _entrypoint_for(repo_dir: Path, repo: str, adapter: AdapterType) -> str:
    if adapter == "go_cli":
        return repo
    if adapter == "node_cli":
        entry = _node_entry(repo_dir)
        return f"node {entry}" if entry else ""
    if adapter == "dockerfile":
        try:
            lines = (repo_dir / "Dockerfile").read_text(
                encoding="utf-8", errors="ignore"
            ).splitlines()
        except OSError:
            lines = []
        found = ""
        for line in lines:
            match = _DOCKER_ENTRY.match(line)
            if match:
                found = match.group(1).strip()
        if found.startswith("["):
            try:
                values = json.loads(found)
                if isinstance(values, list) and values:
                    return " ".join(str(item) for item in values)
            except json.JSONDecodeError:
                pass
        return found
    if adapter == "python_cli":
        return "python main.py"
    if adapter == "http_api":
        spec = _http_api_spec(repo_dir)
        return f"GET /:{spec[0]}" if spec else "http"
    if adapter == "prebuilt_image":
        return _compose_prebuilt_image(repo_dir)
    return ""


def _args_schema_for(adapter: AdapterType) -> dict[str, Any]:
    if adapter == "http_api":
        return {
            "type": "object",
            "properties": {
                "method": {
                    "type": "string",
                    "default": "GET",
                    "description": "HTTP method",
                },
                "path": {
                    "type": "string",
                    "default": "/",
                    "description": "Path relative to the tool API root",
                },
                "query": {"type": "object"},
                "headers": {"type": "object"},
                "body": {},
            },
            "additionalProperties": False,
        }
    if adapter in {
        "go_cli",
        "python_cli",
        "node_cli",
        "dockerfile",
        "prebuilt_image",
    }:
        return {
            "type": "object",
            "properties": {
                "arguments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Command-line arguments passed to the tool",
                }
            },
            "additionalProperties": False,
        }
    return {}


def _python_http_command(repo_dir: Path, port: int) -> tuple[list[str], str] | None:
    candidates: list[Path] = []
    for base in (repo_dir, repo_dir / "src", repo_dir / "app"):
        if not base.is_dir():
            continue
        candidates.extend(sorted(base.glob("*.py")))
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = re.search(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*FastAPI\(", text, re.M)
        if match:
            relative = path.relative_to(repo_dir).with_suffix("")
            module = ".".join(relative.parts)
            return (
                [
                    "uvicorn",
                    f"{module}:{match.group(1)}",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    str(port),
                ],
                "fastapi",
            )
        match = re.search(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*Flask\(", text, re.M)
        if match:
            relative = path.relative_to(repo_dir).with_suffix("")
            module = ".".join(relative.parts)
            return (
                [
                    "flask",
                    "--app",
                    module,
                    "run",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    str(port),
                ],
                "flask",
            )
    return None


def _node_http_command(repo_dir: Path) -> list[str] | None:
    package_path = repo_dir / "package.json"
    if package_path.is_file():
        try:
            package = json.loads(package_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            package = {}
        if isinstance(package, dict):
            scripts = package.get("scripts")
            if isinstance(scripts, dict) and scripts.get("start"):
                return ["npm", "start"]
    entry = _node_entry(repo_dir)
    return ["node", entry] if entry else None


def _dockerfile_for_http(repo_dir: Path, port: int) -> str | None:
    python = _python_http_command(repo_dir, port)
    if python is not None:
        command, framework = python
        extra = ""
        if framework == "fastapi":
            extra = " && pip install --no-cache-dir uvicorn"
        elif framework == "flask":
            extra = " && pip install --no-cache-dir flask"
        return (
            "FROM python:3.12-alpine\n"
            "WORKDIR /app\n"
            "COPY . .\n"
            "ENV PYTHONPATH=/app:/app/src\n"
            "RUN if [ -f requirements.txt ]; then pip install --no-cache-dir -r requirements.txt; "
            "elif [ -f pyproject.toml ]; then pip install --no-cache-dir .; "
            f"fi && pip install --no-cache-dir {framework}{extra}\n"
            f"EXPOSE {port}\n"
            f"CMD {json.dumps(command)}\n"
        )
    node = _node_http_command(repo_dir)
    if node is not None:
        return (
            "FROM node:22-alpine\n"
            "WORKDIR /app\n"
            "COPY package*.json ./\n"
            "RUN if [ -f package-lock.json ]; then npm ci --omit=dev --no-audit --no-fund; "
            "else npm install --omit=dev --no-audit --no-fund; fi\n"
            "COPY . .\n"
            f"EXPOSE {port}\n"
            f"CMD {json.dumps(node)}\n"
        )
    if (repo_dir / "go.mod").is_file():
        return (
            "FROM golang:1.26-alpine AS build\n"
            "WORKDIR /src\n"
            "COPY . .\n"
            "ENV GOPROXY=https://goproxy.cn,https://proxy.golang.org,direct\n"
            "RUN go build -o /out/server .\n"
            "FROM alpine:latest\n"
            "COPY --from=build /out/server /out/server\n"
            f"EXPOSE {port}\n"
            'CMD ["/out/server"]\n'
        )
    return None


def _dockerfile_for_node(repo_dir: Path) -> str | None:
    entry = _node_entry(repo_dir)
    if not entry:
        return None
    entry_path = (repo_dir / entry).resolve()
    try:
        entry_path.relative_to(repo_dir.resolve())
    except ValueError:
        return None
    return (
        "FROM node:22-alpine\n"
        "WORKDIR /app\n"
        "COPY package*.json ./\n"
        "RUN if [ -f package-lock.json ]; then npm ci --include=dev --no-audit --no-fund; "
        "else npm install --include=dev --no-audit --no-fund; fi\n"
        "COPY . .\n"
        "RUN npm run build --if-present\n"
        "RUN npm prune --omit=dev --no-audit --no-fund\n"
        f"ENTRYPOINT {json.dumps(['node', entry])}\n"
    )


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _tail(text: str, limit: int = 1600) -> str:
    clean = text.strip()
    return clean[-limit:] if len(clean) > limit else clean


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "mini-cochise-tool-onboarding",
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _windows_system_proxy() -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return None
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except OSError:
        return None
    server = str(server or "").strip()
    if not server:
        return None
    if ";" in server:
        mapping = dict(
            part.split("=", 1) for part in server.split(";") if "=" in part
        )
        server = str(mapping.get("https") or mapping.get("http") or "").strip()
    if not server:
        return None
    if "://" not in server:
        server = f"http://{server}"
    return server


def _github_proxy() -> str | None:
    for name in ("GITHUB_PROXY", "HTTPS_PROXY", "https_proxy"):
        value = os.getenv(name, "").strip()
        if value:
            return value
    return _windows_system_proxy()


class GitHubToolService:
    """Onboards GitHub tools without executing repository code on the host."""

    def __init__(self, cache_dir: Path | str = PROJECT_ROOT / "tools_cache") -> None:
        self.cache_dir = Path(cache_dir)
        self.repos_dir = self.cache_dir / "repos"
        self.builds_dir = self.cache_dir / "builds"
        self.jobs_dir = self.cache_dir / "jobs"
        self.metadata_dir = self.cache_dir / "metadata"
        self.registry_path = self.cache_dir / "registry.json"
        for directory in (
            self.cache_dir,
            self.repos_dir,
            self.builds_dir,
            self.jobs_dir,
            self.metadata_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, OnboardingJob] = {}
        self._tools: dict[str, ToolManifest] = {}
        self._load_registry()
        self._load_jobs()
        self._seed_metadata_cache()

    def _load_jobs(self) -> None:
        """Load persisted onboarding jobs; stale queued/running jobs fail."""

        try:
            paths = sorted(self.jobs_dir.glob("*.json"))
        except OSError:
            return
        for path in paths:
            try:
                job = OnboardingJob.model_validate_json(
                    path.read_text(encoding="utf-8")
                )
            except Exception:
                continue
            if job.status in {"queued", "running"}:
                job.status = "failed"
                job.stage = "failed"
                job.error = "backend restarted; retry onboarding"
                if not job.finished_at:
                    job.finished_at = datetime.now(timezone.utc).isoformat()
                self._jobs[job.id] = job
                try:
                    self._save_job(job)
                except OSError:
                    pass
            else:
                self._jobs[job.id] = job

    def _load_registry(self) -> None:
        if not self.registry_path.is_file():
            return
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for item in raw if isinstance(raw, list) else []:
            try:
                manifest = ToolManifest.model_validate(item)
            except Exception:
                continue
            self._upgrade_manifest(manifest)
            self._tools[manifest.id] = manifest

    def _upgrade_manifest(self, manifest: ToolManifest) -> None:
        try:
            _, owner, repo = parse_github_url(manifest.repo_url)
        except ValueError:
            return
        slug = f"{owner}__{repo}".lower().replace(".", "-")
        if manifest.adapter_type == "go_cli" and not manifest.artifact_path:
            build_dir = self.builds_dir / f"{slug}-{manifest.commit[:8]}"
            if build_dir.is_dir():
                manifest.artifact_path = self._relative(build_dir)
                manifest.runtime_image = manifest.runtime_image or "alpine:latest"
        if (
            manifest.adapter_type in {"dockerfile", "node_cli", "http_api", "prebuilt_image"}
            and not manifest.runtime_image
        ):
            manifest.runtime_image = (
                f"mini-cochise-tool-{slug}:{manifest.commit[:8]}"
            )
        if manifest.adapter_type in {
            "go_cli",
            "python_cli",
            "node_cli",
            "dockerfile",
            "prebuilt_image",
            "http_api",
        }:
            manifest.args_schema = _args_schema_for(manifest.adapter_type)

    def _save_registry(self) -> None:
        _write_json(
            self.registry_path,
            [manifest.model_dump(mode="json") for manifest in self._tools.values()],
        )

    def _save_job(self, job: OnboardingJob) -> None:
        _write_json(self.jobs_dir / f"{job.id}.json", job.model_dump(mode="json"))

    def _metadata_path(self, owner: str, repo: str) -> Path:
        slug = f"{owner}__{repo}".lower().replace(".", "-")
        return self.metadata_dir / f"{slug}.json"

    def _read_metadata_cache(self, owner: str, repo: str) -> dict[str, str] | None:
        path = self._metadata_path(owner, repo)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        required = ("branch", "license", "language", "commit")
        if any(not isinstance(raw.get(key), str) for key in required):
            return None
        return {key: str(raw[key]) for key in required} | {
            "repo_url": str(raw.get("repo_url") or "")
        }

    def _write_metadata_cache(
        self, owner: str, repo: str, metadata: dict[str, str]
    ) -> None:
        payload = dict(metadata)
        payload["repo_url"] = payload.get("repo_url") or f"https://github.com/{owner}/{repo}"
        payload["fetched_at"] = datetime.now(timezone.utc).isoformat()
        _write_json(self._metadata_path(owner, repo), payload)

    def _seed_metadata_cache(self) -> None:
        for manifest in self._tools.values():
            try:
                _, owner, repo = parse_github_url(manifest.repo_url)
            except ValueError:
                continue
            if self._read_metadata_cache(owner, repo) is not None:
                continue
            if manifest.commit and manifest.license:
                self._write_metadata_cache(
                    owner,
                    repo,
                    {
                        "branch": manifest.default_branch,
                        "license": manifest.license,
                        "language": manifest.language,
                        "commit": manifest.commit,
                        "repo_url": manifest.repo_url,
                    },
                )

    def list_tools(self) -> list[ToolManifest]:
        with self._lock:
            return sorted(self._tools.values(), key=lambda item: item.name)

    def enabled_tools(self) -> list[ToolManifest]:
        with self._lock:
            return [
                tool
                for tool in sorted(self._tools.values(), key=lambda item: item.name)
                if tool.status == "ready" and tool.enabled
            ]

    def resolve_enabled(self, tool_id_or_name: str) -> ToolManifest | None:
        with self._lock:
            exact = self._tools.get(tool_id_or_name)
            if exact is not None and exact.status == "ready" and exact.enabled:
                return exact
            matches = [
                tool
                for tool in self._tools.values()
                if tool.name == tool_id_or_name
                and tool.status == "ready"
                and tool.enabled
            ]
            return matches[0] if len(matches) == 1 else None

    def planner_capabilities(self) -> list[dict[str, Any]]:
        enabled = self.enabled_tools()
        name_counts: dict[str, int] = {}
        for tool in enabled:
            name_counts[tool.name] = name_counts.get(tool.name, 0) + 1
        return [
            {
                "id": tool.id,
                "name": tool.name if name_counts.get(tool.name, 0) == 1 else tool.id,
                "capabilities": tool.capabilities,
                "entrypoint": tool.entrypoint,
                "args_schema": tool.args_schema,
                "timeout_s": tool.timeout_s,
                "network": tool.network,
                "adapter_type": tool.adapter_type,
            }
            for tool in enabled
        ]

    def get_job(self, job_id: str) -> OnboardingJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is not None:
            return job
        path = self.jobs_dir / f"{job_id}.json"
        if not path.is_file():
            raise KeyError(job_id)
        job = OnboardingJob.model_validate_json(path.read_text(encoding="utf-8"))
        with self._lock:
            self._jobs[job_id] = job
        return job

    def list_jobs(self, limit: int = 50) -> list[OnboardingJob]:
        """Recent onboarding jobs, newest ``started_at`` first."""

        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(
            key=lambda item: (str(item.started_at or ""), str(item.id or "")),
            reverse=True,
        )
        try:
            effective = int(limit)
        except (TypeError, ValueError):
            effective = 50
        if effective <= 0:
            return []
        return jobs[:effective]

    def start_onboarding(self, repo_url: str) -> OnboardingJob:
        normalized, owner, repo = parse_github_url(repo_url)
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing.repo_url == normalized
                    and existing.status in {"queued", "running"}
                ):
                    return existing
        job = OnboardingJob(
            id=f"job-{uuid.uuid4().hex[:12]}",
            repo_url=normalized,
            owner=owner,
            repo=repo,
            status="queued",
            stage="queued",
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self._jobs[job.id] = job
        self._save_job(job)
        thread = threading.Thread(
            target=self._run_job,
            args=(job, owner, repo),
            name=f"onboard-{job.id}",
            daemon=True,
        )
        thread.start()
        return job

    def retry_job(self, job_id: str) -> OnboardingJob:
        job = self.get_job(job_id)
        return self.start_onboarding(job.repo_url)

    def _next_tool_id(self, slug: str, job_id: str, repo_url: str) -> str:
        with self._lock:
            active_other = any(
                item.id != job_id
                and item.repo_url == repo_url
                and item.status in {"queued", "running"}
                for item in self._jobs.values()
            )
            if slug not in self._tools and not active_other:
                return slug
        return f"{slug}@{job_id[-8:]}"

    def enable(self, tool_id: str) -> ToolManifest:
        with self._lock:
            tool = next(
                (
                    item
                    for item in self._tools.values()
                    if item.id == tool_id or item.name == tool_id
                ),
                None,
            )
            if tool is None:
                raise KeyError(tool_id)
            if tool.status == "ready" and tool.enabled:
                return tool
            if not tool.healthcheck_passed or not tool.ready_to_enable:
                raise ValueError(
                    "tool is not ready to enable; healthcheck must pass first"
                )
            for other in self._tools.values():
                if (
                    other.id != tool.id
                    and other.repo_url == tool.repo_url
                    and other.enabled
                ):
                    other.enabled = False
            tool.status = "ready"
            tool.enabled = True
            self._save_registry()
            return tool

    def _find_tool(self, tool_id: str) -> ToolManifest | None:
        exact = self._tools.get(tool_id)
        if exact is not None:
            return exact
        matches = [item for item in self._tools.values() if item.name == tool_id]
        return matches[0] if matches else None

    def disable(self, tool_id: str) -> ToolManifest:
        """Disable a registered external tool (always allowed)."""

        with self._lock:
            tool = self._find_tool(tool_id)
            if tool is None:
                raise KeyError(tool_id)
            if tool.enabled:
                tool.enabled = False
                self._save_registry()
            return tool

    def _manifest_path(self, value: str) -> Path | None:
        if not isinstance(value, str) or not value.strip():
            return None
        path = Path(value)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @staticmethod
    def _safe_remove_target(path: Path | None, roots: tuple[Path, ...]) -> bool:
        """Remove a file/dir only when it resolves strictly inside a cache root."""

        if path is None:
            return False
        try:
            resolved = path.resolve()
        except OSError:
            return False
        allowed = False
        for root in roots:
            try:
                root_resolved = root.resolve()
            except OSError:
                continue
            if resolved == root_resolved:
                return False
            if resolved.is_relative_to(root_resolved):
                allowed = True
                break
        if not allowed or not resolved.exists():
            return False
        try:
            if resolved.is_dir():
                shutil.rmtree(resolved)
            else:
                resolved.unlink()
        except OSError:
            return False
        return True

    def remove(self, tool_id: str) -> bool:
        """Remove an external tool registration and its controlled cache files."""

        with self._lock:
            tool = self._find_tool(tool_id)
            if tool is None:
                raise KeyError(tool_id)
            removed_id = tool.id
            clone_path = self._manifest_path(tool.clone_path)
            artifact_path = self._manifest_path(tool.artifact_path)
            log_path = self._manifest_path(tool.log_path)
            self._tools.pop(removed_id, None)
            self._save_registry()
        # Only the controlled cache subdirectories may be cleaned.
        data_roots: tuple[Path, ...] = (
            self.repos_dir.resolve(),
            self.builds_dir.resolve(),
        )
        file_roots: tuple[Path, ...] = (
            self.jobs_dir.resolve(),
            self.metadata_dir.resolve(),
        )
        self._safe_remove_target(
            artifact_path,
            data_roots if artifact_path not in (clone_path, log_path) else (),
        )
        self._safe_remove_target(clone_path, data_roots)
        if log_path is not None and log_path.suffix == ".json":
            self._safe_remove_target(log_path, file_roots)
        try:
            _, owner, repo = parse_github_url(tool.repo_url)
        except ValueError:
            owner = repo = ""
        if owner and repo:
            self._safe_remove_target(self._metadata_path(owner, repo), file_roots)
        return True

    def _update_job(self, job: OnboardingJob, **updates: Any) -> None:
        with self._lock:
            for key, value in updates.items():
                setattr(job, key, value)
            self._save_job(job)

    def _log(self, job: OnboardingJob, message: str) -> None:
        with self._lock:
            job.logs.append(message)
        self._save_job(job)

    def _run_job(self, job: OnboardingJob, owner: str, repo: str) -> None:
        started = time.monotonic()
        try:
            self._update_job(
                job, status="running", stage="fetching", progress=8
            )
            metadata = self._fetch_metadata(owner, repo, job)
            self._update_job(
                job,
                stage="cloning",
                progress=25,
                logs=[*job.logs, f"metadata license={metadata['license']} branch={metadata['branch']}"],
            )
            repo_dir, commit = self._clone(
                owner,
                repo,
                metadata["branch"],
                metadata["commit"],
                job,
            )
            self._update_job(job, stage="detecting", progress=42)
            adapter = detect_repo_type(repo_dir)
            capabilities = _capabilities_for(repo_dir, repo, adapter)
            slug = f"{owner}__{repo}".lower().replace(".", "-")
            tool_id = self._next_tool_id(slug, job.id, job.repo_url)
            http_spec = _http_api_spec(repo_dir) if adapter == "http_api" else None
            manifest = ToolManifest(
                id=tool_id,
                name=repo,
                repo_url=job.repo_url,
                commit=commit,
                license=metadata["license"],
                adapter_type=adapter,
                capabilities=capabilities,
                entrypoint=_entrypoint_for(repo_dir, repo, adapter),
                args_schema=_args_schema_for(adapter),
                healthcheck=(
                    f"GET /:{http_spec[0]}{http_spec[1]}" if http_spec else "--help"
                ),
                network="none",
                timeout_s=30,
                status="metadata_only",
                clone_path=self._relative(repo_dir),
                language=metadata["language"],
                default_branch=metadata["branch"],
                log_path=self._relative(self.jobs_dir / f"{job.id}.json"),
                http_port=http_spec[0] if http_spec else 0,
                http_health_path=http_spec[1] if http_spec else "",
            )
            self._log(
                job,
                f"detected adapter={adapter} capabilities={','.join(capabilities)}",
            )
            preflight_issue = _preflight_issue(repo_dir, adapter)
            if preflight_issue:
                manifest.status = "needs_adapter"
                manifest.error = preflight_issue
                self._remember(manifest)
                self._update_job(
                    job,
                    status="failed",
                    stage="failed",
                    progress=100,
                    error=manifest.error,
                    manifest=manifest,
                    tool_id=tool_id,
                    elapsed_s=round(time.monotonic() - started, 3),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                return

            self._update_job(
                job,
                stage="building",
                progress=62,
                manifest=manifest,
                tool_id=tool_id,
            )
            self._remember(manifest)
            build = self._build(manifest, repo_dir, repo, slug, commit, job)
            if not build["ok"]:
                manifest.status = "failed"
                manifest.error = build["error"]
                self._remember(manifest)
                self._update_job(
                    job,
                    status="failed",
                    stage="failed",
                    progress=100,
                    error=manifest.error,
                    manifest=manifest,
                    tool_id=tool_id,
                    elapsed_s=round(time.monotonic() - started, 3),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                return

            self._update_job(job, stage="healthcheck", progress=86)
            health = self._healthcheck(manifest, build, job)
            if not health["ok"]:
                manifest.status = "failed"
                manifest.error = health["error"]
                manifest.healthcheck_output = health["output"]
                self._remember(manifest)
                self._update_job(
                    job,
                    status="failed",
                    stage="failed",
                    progress=100,
                    error=manifest.error,
                    manifest=manifest,
                    tool_id=tool_id,
                    elapsed_s=round(time.monotonic() - started, 3),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
                return

            manifest.healthcheck_passed = True
            manifest.ready_to_enable = True
            manifest.status = "metadata_only"
            manifest.healthcheck_output = health["output"]
            self._remember(manifest)
            self._update_job(
                job,
                status="completed",
                stage="ready",
                progress=100,
                manifest=manifest,
                tool_id=tool_id,
                elapsed_s=round(time.monotonic() - started, 3),
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
        except Exception as exc:
            self._log(job, f"error: {exc}")
            self._update_job(
                job,
                status="failed",
                stage="failed",
                progress=100,
                error=str(exc),
                elapsed_s=round(time.monotonic() - started, 3),
                finished_at=datetime.now(timezone.utc).isoformat(),
            )

    def _remember(self, manifest: ToolManifest) -> None:
        with self._lock:
            self._tools[manifest.id] = manifest
            self._save_registry()

    @staticmethod
    def _relative(path: Path) -> str:
        try:
            return path.resolve().relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            return str(path)

    def _fetch_metadata(
        self, owner: str, repo: str, job: OnboardingJob
    ) -> dict[str, str]:
        headers = _github_headers()
        cached = self._read_metadata_cache(owner, repo)
        # Use an explicit proxy because the local NO_PROXY value can contain
        # bracketed IPv6 tokens that httpx rejects while parsing env proxies.
        try:
            with httpx.Client(
                timeout=25.0,
                follow_redirects=True,
                trust_env=False,
                proxy=_github_proxy(),
            ) as client:
                response = client.get(
                    f"https://api.github.com/repos/{owner}/{repo}", headers=headers
                )
                if response.status_code != 200:
                    detail = ""
                    try:
                        payload = response.json()
                        if isinstance(payload, dict):
                            detail = str(payload.get("message") or "")
                    except ValueError:
                        detail = response.text[:200]
                    raise RuntimeError(
                        f"GitHub metadata failed: HTTP {response.status_code}"
                        + (f" ({detail})" if detail else "")
                    )
                data = response.json()
                branch = str(data.get("default_branch") or "main")
                license_data = data.get("license") or {}
                license_name = str(
                    license_data.get("spdx_id")
                    or license_data.get("name")
                    or "NOASSERTION"
                )
                language = str(data.get("language") or "")
                commit = ""
                commit_response = client.get(
                    f"https://api.github.com/repos/{owner}/{repo}/commits/{branch}",
                    headers=headers,
                )
                if commit_response.status_code == 200:
                    commit = str(commit_response.json().get("sha") or "")
            if not commit:
                commit = self._remote_commit(job.repo_url, branch)
            if not commit:
                raise RuntimeError("could not resolve repository commit")
        except Exception as exc:
            if cached is not None:
                self._log(
                    job,
                    f"metadata fallback=cache reason={type(exc).__name__}: {exc}",
                )
                return {
                    "branch": cached["branch"],
                    "license": cached["license"],
                    "language": cached["language"],
                    "commit": cached["commit"],
                }
            raise RuntimeError(
                f"{exc}; set GITHUB_TOKEN or retry after the GitHub API limit resets"
            ) from exc
        metadata = {
            "branch": branch,
            "license": license_name,
            "language": language,
            "commit": commit,
        }
        self._write_metadata_cache(owner, repo, metadata)
        return metadata

    def _remote_commit(self, repo_url: str, branch: str) -> str:
        result = subprocess.run(
            ["git", "ls-remote", repo_url, f"refs/heads/{branch}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            cwd=self.cache_dir,
        )
        if result.returncode != 0:
            return ""
        line = (result.stdout or "").strip().splitlines()
        return line[0].split()[0] if line else ""

    def _clone(
        self,
        owner: str,
        repo: str,
        branch: str,
        expected_commit: str,
        job: OnboardingJob,
    ) -> tuple[Path, str]:
        slug = f"{owner}__{repo}".lower().replace(".", "-")
        commit_short = expected_commit[:8] if expected_commit else "head"
        target = self.repos_dir / f"{slug}-{commit_short}"
        if not target.is_dir():
            result = subprocess.run(
                [
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    "--single-branch",
                    "--branch",
                    branch,
                    job.repo_url,
                    str(target),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                cwd=self.cache_dir,
            )
            self._log(
                job,
                f"git clone exit={result.returncode} target={self._relative(target)}",
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"git clone failed: {_tail(result.stderr or result.stdout)}"
                )
        actual = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            cwd=self.cache_dir,
        )
        commit = (actual.stdout or "").strip()
        if actual.returncode != 0 or not commit:
            raise RuntimeError("could not read cloned commit")
        self._log(job, f"pinned commit={commit}")
        return target, commit

    def _build(
        self,
        manifest: ToolManifest,
        repo_dir: Path,
        repo: str,
        slug: str,
        commit: str,
        job: OnboardingJob,
    ) -> dict[str, Any]:
        manifest.status = "building"
        self._remember(manifest)
        out_dir = self.builds_dir / f"{slug}-{commit[:8]}"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        if manifest.adapter_type == "go_cli":
            binary = repo
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                "bridge",
                "-v",
                f"{repo_dir}:/src:ro",
                "-v",
                f"{out_dir}:/out",
                "-w",
                "/src",
                "-e",
                "GOCACHE=/tmp/gocache",
                "-e",
                "GOPATH=/tmp/gopath",
                "-e",
                "GOPROXY=https://goproxy.cn,https://proxy.golang.org,direct",
                "golang:1.26-alpine",
                "sh",
                "-c",
                f"go build -o /out/{binary} .",
            ]
            result = self._run_container(command, timeout=300, job=job)
            if result["returncode"] != 0:
                return {
                    "ok": False,
                    "error": f"go build failed: {_tail(result['output'])}",
                }
            manifest.runtime_image = "alpine:latest"
            manifest.artifact_path = self._relative(out_dir)
            return {
                "ok": True,
                "kind": "binary",
                "binary": binary,
                "out_dir": out_dir,
            }
        if manifest.adapter_type in {"dockerfile", "http_api"}:
            generated_dockerfile: Path | None = None
            if manifest.adapter_type == "http_api" and not (
                (repo_dir / "Dockerfile").is_file()
                or (repo_dir / "Containerfile").is_file()
            ):
                dockerfile_text = _dockerfile_for_http(repo_dir, manifest.http_port)
                if dockerfile_text is None:
                    prebuilt_image = _compose_prebuilt_image(repo_dir)
                    if prebuilt_image:
                        result = self._run_container(
                            ["docker", "pull", prebuilt_image],
                            timeout=300,
                            job=job,
                        )
                        if result["returncode"] != 0:
                            return {
                                "ok": False,
                                "error": (
                                    "http_api image pull failed: "
                                    f"{_tail(result['output'])}"
                                ),
                            }
                        manifest.runtime_image = prebuilt_image
                        return {
                            "ok": True,
                            "kind": "http",
                            "image": prebuilt_image,
                        }
                    return {
                        "ok": False,
                        "error": (
                            "http_api requires a Dockerfile, a prebuilt compose "
                            "image, or a recognized Python/Node/Go server entry"
                        ),
                    }
                generated_dockerfile = out_dir / "Dockerfile.generated"
                generated_dockerfile.write_text(dockerfile_text, encoding="utf-8")
            image = f"mini-cochise-tool-{slug}:{commit[:8]}"
            build_command = ["docker", "build", "--tag", image]
            if generated_dockerfile is not None:
                build_command += ["-f", str(generated_dockerfile)]
            build_command.append(str(repo_dir))
            result = self._run_container(
                build_command,
                timeout=300,
                job=job,
            )
            if result["returncode"] != 0:
                return {
                    "ok": False,
                    "error": f"docker build failed: {_tail(result['output'])}",
                }
            manifest.runtime_image = image
            return {
                "ok": True,
                "kind": "http" if manifest.adapter_type == "http_api" else "image",
                "image": image,
            }
        if manifest.adapter_type == "python_cli":
            main_py = repo_dir / "main.py"
            if not main_py.is_file():
                return {
                    "ok": False,
                    "error": "python_cli requires main.py for MVP healthcheck",
                }
            manifest.runtime_image = "python:3.12-alpine"
            manifest.artifact_path = self._relative(repo_dir)
            return {"ok": True, "kind": "python", "repo_dir": repo_dir}
        if manifest.adapter_type == "node_cli":
            dockerfile_text = _dockerfile_for_node(repo_dir)
            if dockerfile_text is None:
                return {
                    "ok": False,
                    "error": "node_cli requires a package.json bin/main entry",
                }
            generated_dockerfile = out_dir / "Dockerfile.node"
            generated_dockerfile.write_text(dockerfile_text, encoding="utf-8")
            image = f"mini-cochise-tool-{slug}:{commit[:8]}"
            result = self._run_container(
                [
                    "docker",
                    "build",
                    "--tag",
                    image,
                    "-f",
                    str(generated_dockerfile),
                    str(repo_dir),
                ],
                timeout=600,
                job=job,
            )
            if result["returncode"] != 0:
                return {
                    "ok": False,
                    "error": f"node build failed: {_tail(result['output'])}",
                }
            manifest.runtime_image = image
            return {"ok": True, "kind": "image", "image": image}
        if manifest.adapter_type == "prebuilt_image":
            image = _compose_prebuilt_image(repo_dir)
            if not image:
                return {"ok": False, "error": "prebuilt image could not be determined"}
            result = self._run_container(
                ["docker", "pull", image], timeout=300, job=job
            )
            if result["returncode"] != 0:
                return {
                    "ok": False,
                    "error": f"docker pull failed: {_tail(result['output'])}",
                }
            manifest.runtime_image = image
            return {"ok": True, "kind": "image", "image": image}
        return {"ok": False, "error": f"unsupported adapter {manifest.adapter_type}"}

    def _healthcheck(
        self, manifest: ToolManifest, build: dict[str, Any], job: OnboardingJob
    ) -> dict[str, Any]:
        if build["kind"] == "http":
            return self._healthcheck_http(manifest, build, job)
        if build["kind"] == "binary":
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "-v",
                f"{build['out_dir']}:/out:ro",
                "alpine:latest",
                f"/out/{build['binary']}",
                "--help",
            ]
        elif build["kind"] == "image":
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                build["image"],
                "--help",
            ]
        else:
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "-v",
                f"{build['repo_dir']}:/src:ro",
                "python:3.12-alpine",
                "sh",
                "-c",
                "cd /src && python main.py --help",
            ]
        result = self._run_container(command, timeout=45, job=job)
        output = _tail(result["output"])
        if result["returncode"] != 0:
            return {
                "ok": False,
                "error": f"healthcheck failed exit={result['returncode']}: {output}",
                "output": output,
            }
        return {"ok": True, "output": output}

    def _healthcheck_http(
        self, manifest: ToolManifest, build: dict[str, Any], job: OnboardingJob
    ) -> dict[str, Any]:
        if not manifest.http_port or not manifest.http_health_path:
            return {
                "ok": False,
                "error": "http_api requires a discovered port and health endpoint",
                "output": "",
            }
        container = f"mini-cochise-hc-{uuid.uuid4().hex[:12]}"
        started = self._run_container(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--network",
                "none",
                "--name",
                container,
                build["image"],
            ],
            timeout=120,
            job=job,
        )
        if started["returncode"] != 0:
            return {
                "ok": False,
                "error": f"http service failed to start: {_tail(started['output'])}",
                "output": _tail(started["output"]),
            }
        url = (
            f"http://127.0.0.1:{manifest.http_port}"
            f"{manifest.http_health_path or '/'}"
        )
        try:
            check = self._run_container(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    f"container:{container}",
                    "alpine:latest",
                    "sh",
                    "-c",
                    (
                        "i=0; while [ $i -lt 20 ]; do "
                        f"wget -q -O /dev/null {shlex.quote(url)} && exit 0; "
                        "i=$((i+1)); sleep 0.5; done; exit 1"
                    ),
                ],
                timeout=30,
                job=job,
            )
        finally:
            self._run_container(
                ["docker", "rm", "-f", container], timeout=30, job=job
            )
        output = _tail(check["output"])
        if check["returncode"] != 0:
            return {
                "ok": False,
                "error": (
                    f"http healthcheck failed exit={check['returncode']} "
                    f"url={url}: {output}"
                ),
                "output": output,
            }
        return {"ok": True, "output": f"GET {url} -> 2xx/3xx"}

    def _run_container(
        self, command: list[str], *, timeout: int, job: OnboardingJob
    ) -> dict[str, Any]:
        self._log(job, "docker: " + " ".join(command[:6]))
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=self.cache_dir,
        )
        output = (result.stdout or "") + (result.stderr or "")
        if output:
            self._log(job, _tail(output, 600))
        return {"returncode": result.returncode, "output": output}
