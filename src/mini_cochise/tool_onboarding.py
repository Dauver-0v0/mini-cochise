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
InstallRequestStatus = Literal["pending", "installing", "rejected", "failed"]
InstallRequestSource = Literal["user", "agent"]
Compatibility = Literal["likely", "needs_adapter", "unknown"]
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
GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
RECENT_PLUGIN_SEARCH_TTL_S = 30 * 60.0
MAX_RECENT_PLUGIN_CANDIDATES = 200
MAX_PLUGIN_KEYWORDS = 12


class GitHubDiscoveryError(RuntimeError):
    """A real upstream GitHub failure with an HTTP status for the API layer."""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code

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


class GitHubCandidate(StrictModel):
    id: str
    name: str
    full_name: str
    repo_url: str
    description: str
    stars: int = Field(ge=0)
    forks: int = Field(ge=0)
    language: str
    license: str
    default_branch: str
    updated_at: str
    pushed_at: str
    topics: list[str] = Field(default_factory=list)
    archived: bool = False
    adapter_hint: str
    compatibility: Compatibility
    compatibility_label: str
    match_reason: str
    already_installed: bool = False
    existing_tool_id: str | None = None


class GitHubDiscoveryResponse(StrictModel):
    query: str
    search_query: str
    keywords: list[str]
    total_count: int = Field(ge=0)
    candidates: list[GitHubCandidate]


class PluginInstallRequest(StrictModel):
    id: str
    repo_url: str
    full_name: str
    query: str = ""
    reason: str = ""
    source: InstallRequestSource = "user"
    session_id: str | None = None
    status: InstallRequestStatus = "pending"
    job_id: str | None = None
    created_at: str
    decided_at: str | None = None
    error: str = ""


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


def _python_entry(repo_dir: Path) -> str:
    """Return the root-level CLI script used by the lightweight Python adapter.

    ``main.py`` keeps the historical convention.  Repositories that ship a
    small set of standalone CLI scripts (for example one script per CVE) are
    also supported when their root scripts expose a CLI (``argparse``,
    ``sys.argv``, ``click`` or a ``__main__`` guard).  Selection is
    deterministic: CLIs with an ``argparse``/``sys.argv`` parser are preferred,
    then lexical order.  This keeps the adapter useful for small security tools
    without guessing among library modules or test helpers.
    """

    main_py = repo_dir / "main.py"
    if main_py.is_file():
        return "main.py"
    candidates: list[tuple[int, str]] = []
    for path in sorted(repo_dir.glob("*.py")):
        name = path.name
        if name.startswith("_") or name in {"setup.py", "conftest.py"} or name.startswith("test_"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        is_cli = "__main__" in text or "argparse" in text or "sys.argv" in text or "click" in text
        if not is_cli:
            continue
        score = 2 if ("argparse" in text or "sys.argv" in text or "click" in text) else 1
        candidates.append((score, name))
    if not candidates:
        return ""
    best_score = max(score for score, _ in candidates)
    return sorted(name for score, name in candidates if score == best_score)[0]


def _preflight_issue(repo_dir: Path, adapter: AdapterType) -> str:
    if adapter == "unknown":
        return "repository type is not recognized"
    if adapter == "python_cli" and not _python_entry(repo_dir):
        return "python_cli requires a root-level CLI script (argparse/sys.argv/__main__)"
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
        or bool(_python_entry(repo_dir))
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
        return f"python {_python_entry(repo_dir) or 'main.py'}"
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


# Natural-language plugin requests are mapped to English search concepts with
# deterministic rules. No external LLM call is required for discovery.
_KEYWORD_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        r"(?<![a-z0-9])smb(?:client|map|shell)?(?![a-z0-9])|samba|(?<![a-z0-9])cifs(?![a-z0-9])",
        ("smb",),
    ),
    (
        r"(?<![a-z0-9])enumerat(?:e|es|ed|ing|ion|ions|or|ors)?(?![a-z0-9])|(?<![a-z0-9])enum(?![a-z0-9])|(?<![a-z0-9])recon(?:naissance)?(?![a-z0-9])|枚举|信息收集|资产发现|侦察",
        ("enumeration",),
    ),
    (
        r"lateral[\s_-]*movement|lateral[\s_-]*mov(?:e|ing)?|(?<![a-z0-9])lateral(?![a-z0-9])|pivot(?:ing)?|内网横向(?:移动|渗透|攻击|漫游|探测)?|横向(?:移动|渗透|攻击|漫游|探测)?",
        ("lateral movement",),
    ),
    (
        r"(?<![a-z0-9])tunnel(?:ing|ings|ling|led|ed|s|er|ers)?(?![a-z0-9])|内网穿透|隧道|端口复用|流量转发|反向隧道",
        ("tunneling",),
    ),
    (
        r"port[\s_-]*forward(?:ing|er|ers|ed)?|端口转发(?:器)?|端口映射|转发端口|端口代理",
        ("port forwarding",),
    ),
    (
        r"(?<![a-z0-9])fuzz(?:er|ers|ing|es|ed|y)?(?![a-z0-9])|模糊测试|fuzz测试",
        ("fuzzing",),
    ),
    (
        r"目录爆破|路径爆破|目录扫描|路径扫描|目录枚举|路径枚举|目录发现|敏感目录|dir[\s_-]*search|dirsearch|dir[\s_-]*brute(?:force|forcing)?|directory[\s_-]*brute(?:force|forcing)?",
        ("fuzzing", "wordlist"),
    ),
    (
        r"word[\s_-]*lists?|wordlists?|(?:密码|口令|用户|目录|路径|路径名)?字典|词表|字典文件",
        ("wordlist",),
    ),
    (
        r"privilege[\s_-]*escalat(?:e|es|ed|ion|ing)|privesc|elevation[\s_-]*of[\s_-]*privilege|提权(?:工具)?|权限提升|权限升级|本地提权|域提权",
        ("privilege escalation",),
    ),
    (
        r"web[\s_-]*(?:vuln(?:ability)?[\s_-]*)?scan(?:ner|ning|s)?|website[\s_-]*scan(?:ner|ning)?|vuln(?:erability)?[\s_-]*scan(?:ner|ning|s)?|(?<![a-z0-9])webscan(?:ner)?(?![a-z0-9])|web\s*漏洞扫描(?:器)?|web\s*扫描(?:器)?|网页扫描|网站扫描|漏洞扫描(?:器)?|漏洞探测|漏洞检测",
        ("web scan",),
    ),
    (
        r"port[\s_-]*scan(?:ner|ning)?|端口扫描(?:器)?",
        ("port scan",),
    ),
    (
        r"prox(?:y|ies)|代理(?:池|工具)?|反向代理",
        ("proxy",),
    ),
    (
        r"password[\s_-]*(?:brute|spray)|bruteforce|brute[\s_-]*forc(?:e|ing)|密码爆破|口令爆破|密码喷洒|口令喷洒|暴力破解|弱口令",
        ("brute force",),
    ),
    (
        r"command[\s_-]*(?:and|&)[\s_-]*control|(?<![a-z0-9])c2(?![a-z0-9])|远控|命令控制|后渗透|cobalt[\s_-]*strike",
        ("command and control",),
    ),
    (
        r"active[\s_-]*directory|活动目录|域渗透|域控|域内渗透",
        ("active directory",),
    ),
    (
        r"kerberoast(?:ing)?|as[\s_-]*rep[\s_-]*roast|kerberos",
        ("kerberos",),
    ),
    (
        r"web[\s_-]*shell|webshell|一句话木马|网页木马",
        ("webshell",),
    ),
    (
        r"reverse[\s_-]*shell|反弹shell|反弹\s*shell",
        ("reverse shell",),
    ),
    (
        r"sql[\s_-]*inject(?:ion|or)?|(?<![a-z0-9])sqli(?![a-z0-9])|sql注入",
        ("sql injection",),
    ),
    (
        r"(?<![a-z0-9])xss(?![a-z0-9])|cross[\s_-]*site[\s_-]*scripting|跨站脚本",
        ("xss",),
    ),
    (
        r"(?<![a-z0-9])ssrf(?![a-z0-9])|server[\s_-]*side[\s_-]*request[\s_-]*forgery",
        ("ssrf",),
    ),
    (
        r"(?<![a-z0-9])osint(?![a-z0-9])|open[\s_-]*source[\s_-]*intelligence|开源情报",
        ("osint",),
    ),
    (
        r"exploit(?:s|ation|ing)?|exploitdb|漏洞利用",
        ("exploit",),
    ),
    (
        r"security(?:[\s_-]*tools?)?|网络安全|安全工具|安全研究|红队工具|渗透工具",
        ("security tool",),
    ),
    (
        r"penetration[\s_-]*testing|pentest(?:ing)?|渗透测试(?:工具)?|红队",
        ("penetration testing",),
    ),
]

_STOPWORDS = {
    "a",
    "an",
    "the",
    "for",
    "to",
    "of",
    "in",
    "on",
    "and",
    "or",
    "with",
    "that",
    "this",
    "can",
    "could",
    "would",
    "should",
    "do",
    "does",
    "did",
    "is",
    "are",
    "be",
    "been",
    "me",
    "my",
    "i",
    "we",
    "you",
    "some",
    "any",
    "good",
    "best",
    "useful",
    "find",
    "search",
    "discover",
    "recommend",
    "recommendation",
    "recommendations",
    "need",
    "needs",
    "want",
    "wants",
    "looking",
    "look",
    "about",
    "from",
    "by",
    "as",
    "at",
    "it",
    "its",
    "their",
    "there",
    "here",
    "how",
    "what",
    "which",
    "who",
    "when",
    "where",
    "why",
    "not",
    "no",
    "yes",
    "please",
    "thanks",
    "like",
    "similar",
    "something",
    "anything",
    "open",
    "source",
    "github",
    "repo",
    "repository",
    "repositories",
    "plugins",
    "plugin",
    "extension",
    "extensions",
    "tools",
    "tool",
    "utility",
    "utilities",
    "app",
    "apps",
    "application",
    "applications",
    "program",
    "programs",
    "software",
    "cli",
    "command",
    "command-line",
    "line",
    "web",
    "website",
    "http",
    "https",
    "network",
}


def _build_keyword_regex() -> tuple[re.Pattern[str], dict[str, tuple[str, ...]]]:
    ordered = sorted(
        enumerate(_KEYWORD_RULES), key=lambda item: len(item[1][0]), reverse=True
    )
    parts: list[str] = []
    mapping: dict[str, tuple[str, ...]] = {}
    for index, (_original_index, (pattern, keywords)) in enumerate(ordered):
        name = f"k{index}"
        parts.append(f"(?P<{name}>{pattern})")
        mapping[name] = keywords
    return re.compile("|".join(parts), re.IGNORECASE), mapping


_KEYWORD_RE, _KEYWORD_GROUP_MAP = _build_keyword_regex()


def extract_plugin_keywords(query: str) -> list[str]:
    """Map a Chinese/English natural-language query to English search keywords."""

    text = str(query or "")
    keywords: list[str] = []
    spans: list[tuple[int, int]] = []
    for match in _KEYWORD_RE.finditer(text):
        group = match.lastgroup
        if group is None:
            continue
        spans.append((match.start(), match.end()))
        for keyword in _KEYWORD_GROUP_MAP.get(group, ()):
            if keyword not in keywords:
                keywords.append(keyword)
    pieces: list[str] = []
    last = 0
    for start, end in spans:
        pieces.append(text[last:start])
        last = end
    pieces.append(text[last:])
    remainder = " ".join(pieces)
    for raw_token in re.findall(r"[A-Za-z][A-Za-z0-9_.+#-]*", remainder):
        token = raw_token.lower().strip("._+#-")
        if len(token) < 2 or token in _STOPWORDS or token in keywords:
            continue
        keywords.append(token)
        if len(keywords) >= MAX_PLUGIN_KEYWORDS:
            break
    return keywords[:MAX_PLUGIN_KEYWORDS]


def _quote_github_keyword(keyword: str) -> str:
    if re.fullmatch(r"[a-z0-9_.+-]+", keyword):
        return keyword
    cleaned = keyword.replace('"', " ").strip()
    return f'"{cleaned}"'


def build_github_search_query(keywords: list[str]) -> str:
    """Compose an official GitHub repository-search query for public repos."""

    terms = " OR ".join(_quote_github_keyword(keyword) for keyword in keywords)
    return f"{terms} is:public"


def _safe_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _header_value(headers: Any, name: str) -> str:
    if not headers:
        return ""
    try:
        value = headers.get(name)
        if value is not None:
            return str(value)
        lower_name = name.lower()
        for key, item in headers.items():
            if str(key).lower() == lower_name:
                return str(item)
    except Exception:
        return ""
    return ""


def _github_error_message(response: Any) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            message = str(payload.get("message") or "").strip()
            if message:
                return message[:300]
    except Exception:
        pass
    try:
        return str(getattr(response, "text", "") or "").strip()[:300]
    except Exception:
        return ""


def _license_name(value: Any) -> str:
    if isinstance(value, dict):
        name = str(value.get("spdx_id") or value.get("name") or "").strip()
        return name or "NOASSERTION"
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "NOASSERTION"


def _normalize_match_text(value: Any) -> str:
    text = str(value or "").lower()
    text = re.sub(r"[-_/]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_listing_repo(item: dict[str, Any]) -> bool:
    """Filter curated link lists that are not runnable tool repositories."""

    name = str(item.get("name") or "").strip().lower()
    description = str(item.get("description") or "").strip().lower()
    topics = {
        str(topic).strip().lower()
        for topic in (item.get("topics") or [])
        if isinstance(topic, str)
    }
    return (
        name.startswith("awesome-")
        or "awesome-list" in topics
        or description.startswith("a curated list")
        or description.startswith("curated list")
        or description.startswith("list of ")
    )


def _compatibility_hint(item: dict[str, Any]) -> tuple[str, Compatibility, str]:
    """Estimate adapter fit from search metadata only; never a preflight claim."""

    language = str(item.get("language") or "").strip()
    lower = language.lower()
    archived = bool(item.get("archived"))
    base_hints: dict[str, tuple[Compatibility, str]] = {
        "go": ("likely", "go_cli（初步估计，以接入预检为准）"),
        "python": (
            "unknown",
            "python_cli（根目录 main.py 或可识别的 CLI 脚本，依赖将按 requirements.txt 构建，以接入预检为准）",
        ),
        "javascript": (
            "likely",
            "node_cli（需 package.json 入口，以接入预检为准）",
        ),
        "typescript": (
            "likely",
            "node_cli（需 package.json 入口，以接入预检为准）",
        ),
        "dockerfile": ("likely", "dockerfile（初步估计，以接入预检为准）"),
    }
    if archived:
        base = base_hints.get(lower)
        hint = (
            f"{base[1]}；仓库已归档，以接入预检为准"
            if base is not None
            else "仓库已归档，适配方式待接入预检确认"
        )
        return (
            hint,
            "needs_adapter",
            "仓库已归档，可能需要适配（初步估计，以接入预检为准）",
        )
    if lower in base_hints:
        compatibility, hint = base_hints[lower]
        if compatibility == "likely":
            label = "初步判断可能兼容，以接入预检为准"
        else:
            label = "可能需要适配（初步估计，以接入预检为准）"
        return hint, compatibility, label
    if lower:
        return (
            f"暂无确认的自动适配器（{language}），可能需要人工适配（以接入预检为准）",
            "needs_adapter",
            "可能需要适配（初步估计，以接入预检为准）",
        )
    return (
        "适配方式待接入预检识别",
        "unknown",
        "兼容性未知，以接入预检为准",
    )


def _match_reason(item: dict[str, Any], keywords: list[str]) -> str:
    fields = {
        "名称": _normalize_match_text(item.get("name")),
        "描述": _normalize_match_text(item.get("description")),
        "topics": _normalize_match_text(
            " ".join(
                str(topic) for topic in (item.get("topics") or []) if isinstance(topic, str)
            )
        ),
    }
    matched: list[str] = []
    matched_fields: set[str] = set()
    for keyword in keywords:
        needle = _normalize_match_text(keyword)
        if not needle:
            continue
        hit_fields = [
            field_name
            for field_name, haystack in fields.items()
            if needle in haystack
        ]
        if hit_fields:
            matched.append(keyword)
            matched_fields.update(hit_fields)
    if matched:
        where = "/".join(
            name for name in ("名称", "描述", "topics") if name in matched_fields
        )
        return f"{where}命中关键词：{'、'.join(matched[:6])}（基于仓库公开元数据）"
    return "名称/描述/topics 未发现与关键词的直接重叠；结果来自 GitHub 搜索排序"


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
        self.install_requests_path = self.cache_dir / "install_requests.json"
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
        self._install_requests: list[PluginInstallRequest] = []
        self._recent_plugin_candidates: dict[str, dict[str, float]] = {}
        self._load_registry()
        self._load_jobs()
        self._load_install_requests()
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

    def _load_install_requests(self) -> None:
        path = self.install_requests_path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        items = raw.get("requests") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return
        loaded: list[PluginInstallRequest] = []
        for item in items:
            try:
                loaded.append(PluginInstallRequest.model_validate(item))
            except Exception:
                continue
        loaded.sort(
            key=lambda request: (request.created_at, request.id),
            reverse=True,
        )
        self._install_requests = loaded

    def _save_install_requests(self) -> None:
        _write_json(
            self.install_requests_path,
            [
                request.model_dump(mode="json")
                for request in self._install_requests
            ],
        )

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

    # ------------------------------------------------------------------ plugin discovery
    def _search_github_public_repositories(
        self, search_query: str, limit: int
    ) -> dict[str, Any]:
        """Call GitHub's official repository search API with real failures."""

        try:
            with httpx.Client(
                timeout=25.0,
                follow_redirects=True,
                trust_env=False,
                proxy=_github_proxy(),
            ) as client:
                response = client.get(
                    GITHUB_SEARCH_URL,
                    headers=_github_headers(),
                    params={"q": search_query, "per_page": limit},
                )
        except httpx.TimeoutException as exc:
            raise GitHubDiscoveryError(
                "GitHub 搜索请求超时，请稍后重试或检查 GITHUB_PROXY/HTTPS_PROXY 设置",
                status_code=504,
            ) from exc
        except Exception as exc:
            raise GitHubDiscoveryError(
                f"GitHub 搜索请求失败：{type(exc).__name__}: {exc}",
                status_code=502,
            ) from exc

        status = _safe_int(getattr(response, "status_code", 0))
        if status != 200:
            message = _github_error_message(response)
            headers = getattr(response, "headers", {}) or {}
            remaining = _header_value(headers, "x-ratelimit-remaining")
            retry_after = _header_value(headers, "retry-after")
            lowered = message.lower()
            rate_limited = (
                status == 429
                or remaining == "0"
                or "rate limit" in lowered
                or "secondary rate" in lowered
            )
            if rate_limited:
                retry_hint = (
                    f"（建议等待 {retry_after} 秒）" if retry_after.strip() else ""
                )
                raise GitHubDiscoveryError(
                    f"GitHub 搜索触发限流（HTTP {status}）：{message or 'rate limit exceeded'}。"
                    f"请设置 GITHUB_TOKEN 后重试{retry_hint}，或等待限流窗口重置。",
                    status_code=429,
                )
            if status == 403:
                raise GitHubDiscoveryError(
                    f"GitHub 搜索被拒绝（HTTP 403）：{message or 'forbidden'}。"
                    "请检查 GITHUB_TOKEN 是否有效，或设置令牌后重试。",
                    status_code=502,
                )
            raise GitHubDiscoveryError(
                f"GitHub 搜索失败（HTTP {status}）：{message or 'unexpected response'}",
                status_code=502,
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise GitHubDiscoveryError(
                "GitHub 搜索返回了无法解析的 JSON 响应", status_code=502
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise GitHubDiscoveryError(
                "GitHub 搜索响应缺少 items 列表", status_code=502
            )
        return payload

    def _installed_tool_map(self) -> dict[str, str]:
        """Map normalized repo URLs to the best registered external tool id."""

        manifests = sorted(
            self.list_tools(),
            key=lambda tool: (
                not tool.enabled,
                tool.status != "ready",
                tool.id,
            ),
        )
        installed: dict[str, str] = {}
        for tool in manifests:
            key = tool.repo_url.strip().rstrip("/").lower()
            if key and key not in installed:
                installed[key] = tool.id
        return installed

    @staticmethod
    def _candidate_from_github_item(
        item: dict[str, Any],
        keywords: list[str],
        existing_tool_id: str | None,
    ) -> GitHubCandidate | None:
        if item.get("private") is True:
            return None
        if _is_listing_repo(item):
            return None
        visibility = str(item.get("visibility") or "public").strip().lower()
        if visibility not in {"", "public"}:
            return None
        raw_full_name = str(item.get("full_name") or "").strip()
        raw_url = str(
            item.get("html_url") or f"https://github.com/{raw_full_name}"
        ).strip()
        try:
            repo_url, owner, repo = parse_github_url(raw_url)
        except ValueError:
            return None
        full_name = raw_full_name
        if full_name.lower() != f"{owner}/{repo}".lower():
            full_name = f"{owner}/{repo}"
        raw_id = item.get("id")
        candidate_id = (
            str(raw_id).strip()
            if raw_id is not None and str(raw_id).strip()
            else repo_url
        )
        raw_topics = item.get("topics")
        topics: list[str] = []
        if isinstance(raw_topics, list):
            for topic in raw_topics:
                if isinstance(topic, str) and topic.strip() and topic.strip() not in topics:
                    topics.append(topic.strip())
        hint, compatibility, label = _compatibility_hint(item)
        return GitHubCandidate(
            id=candidate_id,
            name=str(item.get("name") or repo).strip() or repo,
            full_name=full_name,
            repo_url=repo_url,
            description=str(item.get("description") or "").strip(),
            stars=_safe_int(item.get("stargazers_count")),
            forks=_safe_int(item.get("forks_count")),
            language=str(item.get("language") or "").strip(),
            license=_license_name(item.get("license")),
            default_branch=str(item.get("default_branch") or "main").strip() or "main",
            updated_at=str(item.get("updated_at") or "").strip(),
            pushed_at=str(item.get("pushed_at") or "").strip(),
            topics=topics,
            archived=bool(item.get("archived")),
            adapter_hint=hint,
            compatibility=compatibility,
            compatibility_label=label,
            match_reason=_match_reason(item, keywords),
            already_installed=existing_tool_id is not None,
            existing_tool_id=existing_tool_id,
        )

    def discover_github_plugins(
        self,
        query: str,
        limit: int = 5,
        *,
        session_id: str | None = None,
        remember: bool = False,
    ) -> GitHubDiscoveryResponse:
        """Discover public GitHub repositories for a natural-language plugin need."""

        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must not be empty")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be an integer between 1 and 20")
        raw_query = query.strip()
        keywords = extract_plugin_keywords(raw_query)
        if not keywords:
            raise ValueError(
                "无法从查询中提取可用的英文检索词，请描述插件用途"
                "（例如：SMB 枚举、端口转发、目录爆破）"
            )
        search_query = build_github_search_query(keywords)
        payload = self._search_github_public_repositories(search_query, limit)
        installed = self._installed_tool_map()
        candidates: list[GitHubCandidate] = []
        for item in payload.get("items", [])[:limit]:
            if not isinstance(item, dict):
                continue
            try:
                normalized, _owner, _repo = parse_github_url(
                    str(
                        item.get("html_url")
                        or f"https://github.com/{item.get('full_name') or ''}"
                    ).strip()
                )
            except ValueError:
                normalized = ""
            existing_tool_id = installed.get(normalized.lower()) if normalized else None
            candidate = self._candidate_from_github_item(
                item, keywords, existing_tool_id
            )
            if candidate is not None:
                candidates.append(candidate)
        if remember:
            self.remember_recent_plugin_candidates(
                session_id, [candidate.repo_url for candidate in candidates]
            )
        return GitHubDiscoveryResponse(
            query=raw_query,
            search_query=search_query,
            keywords=keywords,
            total_count=_safe_int(payload.get("total_count")),
            candidates=candidates,
        )

    @staticmethod
    def _plugin_session_key(session_id: str | None) -> str:
        value = str(session_id).strip() if session_id is not None else ""
        return value or "__default__"

    def remember_recent_plugin_candidates(
        self, session_id: str | None, repo_urls: list[str]
    ) -> None:
        now = time.monotonic()
        key = self._plugin_session_key(session_id)
        with self._lock:
            bucket = self._recent_plugin_candidates.setdefault(key, {})
            for url, recorded_at in list(bucket.items()):
                if now - recorded_at > RECENT_PLUGIN_SEARCH_TTL_S:
                    bucket.pop(url, None)
            for repo_url in repo_urls:
                try:
                    normalized, _owner, _repo = parse_github_url(repo_url)
                except ValueError:
                    continue
                bucket.pop(normalized, None)
                bucket[normalized] = now
            while len(bucket) > MAX_RECENT_PLUGIN_CANDIDATES:
                oldest = next(iter(bucket), None)
                if oldest is None:
                    break
                bucket.pop(oldest, None)

    def is_recent_plugin_candidate(
        self,
        session_id: str | None,
        repo_url: str,
        *,
        ttl_s: float = RECENT_PLUGIN_SEARCH_TTL_S,
    ) -> bool:
        """Whether a repo URL was really returned to this session recently."""

        try:
            normalized, _owner, _repo = parse_github_url(str(repo_url or ""))
        except ValueError:
            return False
        key = self._plugin_session_key(session_id)
        now = time.monotonic()
        with self._lock:
            bucket = self._recent_plugin_candidates.get(key)
            if not bucket:
                return False
            recorded_at = bucket.get(normalized)
            if recorded_at is None:
                return False
            if now - recorded_at > ttl_s:
                bucket.pop(normalized, None)
                return False
            return True

    # ------------------------------------------------------------------ plugin install requests
    def _find_install_request(self, request_id: str) -> PluginInstallRequest:
        for request in self._install_requests:
            if request.id == request_id:
                return request
        raise KeyError(request_id)

    def _sync_install_request(self, request: PluginInstallRequest) -> bool:
        if request.status != "installing" or not request.job_id:
            return False
        try:
            job = self.get_job(request.job_id)
        except KeyError:
            return False
        if job.status == "failed":
            request.status = "failed"
            request.error = job.error or "onboarding failed"
            return True
        return False

    def create_install_request(
        self,
        *,
        repo_url: str,
        query: str = "",
        reason: str = "",
        source: InstallRequestSource = "user",
        session_id: str | None = None,
    ) -> PluginInstallRequest:
        """Persist a pending approval request without starting any job."""

        normalized, owner, repo = parse_github_url(repo_url)
        if source not in {"user", "agent"}:
            raise ValueError("source must be 'user' or 'agent'")
        clean_session = str(session_id).strip() if session_id is not None else None
        request = PluginInstallRequest(
            id=f"req-{uuid.uuid4().hex[:12]}",
            repo_url=normalized,
            full_name=f"{owner}/{repo}",
            query=str(query or "").strip(),
            reason=str(reason or "").strip(),
            source=source,
            session_id=clean_session or None,
            status="pending",
            job_id=None,
            created_at=datetime.now(timezone.utc).isoformat(),
            decided_at=None,
            error="",
        )
        with self._lock:
            self._install_requests.insert(0, request)
            self._save_install_requests()
        return request.model_copy(deep=True)

    def list_install_requests(self) -> list[PluginInstallRequest]:
        with self._lock:
            changed = False
            for request in self._install_requests:
                if self._sync_install_request(request):
                    changed = True
            if changed:
                self._save_install_requests()
            return [request.model_copy(deep=True) for request in self._install_requests]

    def approve_install_request(self, request_id: str) -> PluginInstallRequest:
        """Start the existing onboarding pipeline for an approved pending request."""

        with self._lock:
            request = self._find_install_request(request_id)
            if self._sync_install_request(request):
                self._save_install_requests()
            if request.status == "installing":
                return request.model_copy(deep=True)
            if request.status != "pending":
                raise ValueError(
                    f"install request is {request.status} and cannot be approved"
                )
            try:
                job = self.start_onboarding(request.repo_url)
            except Exception as exc:
                request.status = "failed"
                request.error = str(exc) or type(exc).__name__
                request.decided_at = datetime.now(timezone.utc).isoformat()
                self._save_install_requests()
                raise GitHubDiscoveryError(
                    f"启动插件接入失败：{request.error}", status_code=502
                ) from exc
            request.status = "installing"
            request.job_id = job.id
            request.decided_at = datetime.now(timezone.utc).isoformat()
            request.error = ""
            self._save_install_requests()
            return request.model_copy(deep=True)

    def reject_install_request(
        self, request_id: str, reason: str = ""
    ) -> PluginInstallRequest:
        with self._lock:
            request = self._find_install_request(request_id)
            if self._sync_install_request(request):
                self._save_install_requests()
            if request.status == "rejected":
                return request.model_copy(deep=True)
            if request.status != "pending":
                raise ValueError(
                    f"install request is {request.status} and cannot be rejected"
                )
            request.status = "rejected"
            request.decided_at = datetime.now(timezone.utc).isoformat()
            request.error = str(reason or "").strip()
            self._save_install_requests()
            return request.model_copy(deep=True)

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
            entry = _python_entry(repo_dir)
            if not entry:
                return {
                    "ok": False,
                    "error": "python_cli requires a root-level CLI script (argparse/sys.argv/__main__)",
                }
            image = f"mini-cochise-tool-{slug}:{commit[:8]}"
            # Always build a small dependency image.  Many single-file PoC
            # scripts import ``requests`` without shipping a requirements.txt;
            # the base image keeps that common client available.  Optional
            # requirements.txt / pyproject.toml dependencies are installed in
            # the same layer.
            lines = [
                "FROM python:3.12-alpine",
                "WORKDIR /app",
                "COPY . /app",
            ]
            if (repo_dir / "requirements.txt").is_file():
                lines.append(
                    "RUN pip install --no-cache-dir requests -r requirements.txt"
                )
            elif (repo_dir / "pyproject.toml").is_file():
                lines.append("RUN pip install --no-cache-dir . requests")
            else:
                lines.append("RUN pip install --no-cache-dir requests")
            dockerfile = out_dir / "Dockerfile.python"
            dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = self._run_container(
                [
                    "docker",
                    "build",
                    "--tag",
                    image,
                    "-f",
                    str(dockerfile),
                    str(repo_dir),
                ],
                timeout=600,
                job=job,
            )
            if result["returncode"] != 0:
                return {
                    "ok": False,
                    "error": "python plugin image build failed: "
                    + _tail(result["output"]),
                }
            manifest.runtime_image = image
            manifest.artifact_path = self._relative(repo_dir)
            return {
                "ok": True,
                "kind": "python",
                "repo_dir": repo_dir,
                "image": manifest.runtime_image,
            }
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
            python_image = build.get("image") or manifest.runtime_image or "python:3.12-alpine"
            entry = manifest.entrypoint.strip()
            if entry.startswith("python "):
                entry = entry[len("python ") :].strip()
            if not entry or "/" in entry or "\\" in entry or entry in {".", ".."}:
                return {
                    "ok": False,
                    "error": "python_cli entrypoint is invalid",
                }
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "-v",
                f"{build['repo_dir']}:/src:ro",
                python_image,
                "sh",
                "-c",
                f'cd /src && python "{entry}" --help',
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
