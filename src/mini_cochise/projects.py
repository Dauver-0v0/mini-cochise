"""Project workspace persistence (target, scope, instructions, RoE, memory)."""

from __future__ import annotations

import math
import threading
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .layout import DataLayout, is_safe_id
from .storage import atomic_write_json, read_json, utc_now_iso

DEFAULT_CONFIRM_TOOLS = ["run_shell"]


class RoePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_confirmation: bool = False
    confirm_tools: list[str] = Field(default_factory=lambda: list(DEFAULT_CONFIRM_TOOLS))
    notes: str = ""

    @field_validator("confirm_tools")
    @classmethod
    def _clean_tools(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            item = value.strip()
            if item and item not in cleaned:
                cleaned.append(item)
        return cleaned


class MemoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    text: str
    tags: list[str] = Field(default_factory=list)
    source_session_id: str | None = None
    created_at: str


class ProjectError(ValueError):
    """Invalid project payload."""


class ProjectBudgetExceeded(RuntimeError):
    """Project cumulative budget has been exhausted."""


def _clean_budget_tokens(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProjectError("budget_tokens must be an integer >= 0")
    return int(value)


def _clean_budget_cost(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProjectError("budget_cost must be a number >= 0")
    cleaned = float(value)
    if not math.isfinite(cleaned) or cleaned < 0:
        raise ProjectError("budget_cost must be a number >= 0")
    return cleaned


def _with_defaults(raw: dict[str, Any]) -> dict[str, Any]:
    raw.setdefault("description", "")
    raw.setdefault("target_url", "")
    raw.setdefault("scope", [])
    raw.setdefault("instructions", "")
    raw.setdefault("roe", {})
    raw.setdefault("memory", [])
    raw.setdefault("created_at", utc_now_iso())
    raw.setdefault("updated_at", raw["created_at"])
    # 0.6.2 project budget fields (older project files lack them).
    try:
        raw["budget_tokens"] = _clean_budget_tokens(raw.get("budget_tokens", 0) or 0)
    except ProjectError:
        raw["budget_tokens"] = 0
    try:
        raw["budget_cost"] = _clean_budget_cost(raw.get("budget_cost", 0.0) or 0.0)
    except ProjectError:
        raw["budget_cost"] = 0.0
    return raw


def _validate_target_url(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ProjectError("target_url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ProjectError("target_url must not contain credentials")
    try:
        parsed.port
    except ValueError as exc:
        raise ProjectError("target_url contains an invalid port") from exc
    return raw


def _clean_scope(values: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    for value in values or []:
        if not isinstance(value, str):
            raise ProjectError("scope entries must be strings")
        item = value.strip()
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


def _clean_tags(values: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    for value in values or []:
        if not isinstance(value, str):
            raise ProjectError("tags entries must be strings")
        item = value.strip()
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


class ProjectStore:
    """Thread-safe JSON-file backed project store (0.6.2 project-scoped layout).

    New projects are written to ``<data_dir>/projects/<pid>/project.json``.
    Existing legacy files at ``<data_dir>/workspace/projects/<pid>.json`` are
    still read as a fallback (new path wins when both exist).
    """

    def __init__(self, data_dir: Path | str) -> None:
        # ``data_dir`` is the global data directory (same meaning as in the
        # 0.6.2 data layout contract).
        self.data_dir = Path(data_dir)
        self.layout = DataLayout(self.data_dir)
        self.dir = self.layout.projects_root
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _validate_id(self, project_id: str) -> str:
        if (
            not isinstance(project_id, str)
            or not project_id
            or "/" in project_id
            or "\\" in project_id
            or ".." in project_id
            or "\x00" in project_id
        ):
            raise ProjectError("invalid project id")
        return project_id

    def _path(self, project_id: str) -> Path:
        """New-layout path (write target) for a project."""

        self._validate_id(project_id)
        try:
            return self.layout.project_file(project_id)
        except ValueError as exc:
            raise ProjectError("invalid project id") from exc

    def _legacy_path(self, project_id: str) -> Path:
        self._validate_id(project_id)
        try:
            return self.layout.legacy_project_file(project_id)
        except ValueError as exc:
            raise ProjectError("invalid project id") from exc

    def _locate(self, project_id: str) -> Path | None:
        new_path = self._path(project_id)
        if new_path.is_file():
            return new_path
        legacy = self._legacy_path(project_id)
        if legacy.is_file():
            return legacy
        return None

    def _read(self, project_id: str) -> dict[str, Any]:
        path = self._locate(project_id)
        if path is None:
            raise KeyError(project_id)
        raw = read_json(path)
        if not isinstance(raw, dict):
            raise KeyError(project_id)
        raw = dict(raw)
        raw.setdefault("id", project_id)
        return _with_defaults(raw)

    def _write(self, project: dict[str, Any]) -> None:
        atomic_write_json(self._path(project["id"]), project)

    def create(
        self,
        *,
        name: str,
        description: str = "",
        target_url: str = "",
        scope: list[str] | None = None,
        instructions: str = "",
        roe: dict[str, Any] | RoePolicy | None = None,
        budget_tokens: int = 0,
        budget_cost: float = 0.0,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ProjectError("name is required")
        if len(clean_name) > 120:
            raise ProjectError("name must be at most 120 characters")
        try:
            policy = (
                roe
                if isinstance(roe, RoePolicy)
                else RoePolicy.model_validate(roe or {})
            )
        except ValidationError as exc:
            raise ProjectError(f"invalid roe policy: {exc}") from exc
        now = utc_now_iso()
        project = {
            "id": f"proj-{uuid.uuid4().hex[:10]}",
            "name": clean_name,
            "description": (description or "").strip(),
            "target_url": _validate_target_url(target_url or ""),
            "scope": _clean_scope(scope),
            "instructions": (instructions or "").strip(),
            "roe": policy.model_dump(mode="json"),
            "created_at": now,
            "updated_at": now,
            "memory": [],
            "budget_tokens": _clean_budget_tokens(budget_tokens),
            "budget_cost": _clean_budget_cost(budget_cost),
        }
        with self._lock:
            self._write(project)
        return project

    def get(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            return self._read(project_id)

    def get_optional(self, project_id: str) -> dict[str, Any] | None:
        try:
            return self.get(project_id)
        except (KeyError, ProjectError):
            return None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            projects: list[dict[str, Any]] = []
            seen: set[str] = set()
            paths: list[Path] = []
            # New layout first (wins on duplicates), legacy second.
            if self.layout.projects_root.is_dir():
                paths.extend(
                    sorted(self.layout.projects_root.glob("*/project.json"), key=lambda p: p.parent.name)
                )
            if self.layout.legacy_projects_dir.is_dir():
                paths.extend(
                    sorted(self.layout.legacy_projects_dir.glob("*.json"))
                )
            for path in paths:
                raw = read_json(path)
                if not isinstance(raw, dict) or not raw.get("id"):
                    continue
                project_id = str(raw["id"])
                if not is_safe_id(project_id):
                    continue
                if project_id in seen:
                    continue
                is_new = path.parent == self.layout.projects_root / project_id
                is_legacy = path.parent == self.layout.legacy_projects_dir
                if not (is_new or is_legacy):
                    continue
                seen.add(project_id)
                projects.append(_with_defaults(dict(raw)))
        return sorted(
            projects, key=lambda item: str(item.get("updated_at") or ""), reverse=True
        )

    def update(self, project_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            project = self._read(project_id)
            if "name" in changes and changes["name"] is not None:
                clean_name = str(changes["name"]).strip()
                if not clean_name:
                    raise ProjectError("name must not be empty")
                if len(clean_name) > 120:
                    raise ProjectError("name must be at most 120 characters")
                project["name"] = clean_name
            if "description" in changes and changes["description"] is not None:
                project["description"] = str(changes["description"]).strip()
            if "target_url" in changes and changes["target_url"] is not None:
                project["target_url"] = _validate_target_url(str(changes["target_url"]))
            if "scope" in changes and changes["scope"] is not None:
                project["scope"] = _clean_scope(changes["scope"])
            if "instructions" in changes and changes["instructions"] is not None:
                project["instructions"] = str(changes["instructions"]).strip()
            if "roe" in changes and changes["roe"] is not None:
                current = dict(project.get("roe") or {})
                incoming = changes["roe"]
                if isinstance(incoming, RoePolicy):
                    incoming = incoming.model_dump(mode="json")
                try:
                    merged = RoePolicy.model_validate({**current, **incoming})
                except ValidationError as exc:
                    raise ProjectError(f"invalid roe policy: {exc}") from exc
                project["roe"] = merged.model_dump(mode="json")
            if "budget_tokens" in changes and changes["budget_tokens"] is not None:
                project["budget_tokens"] = _clean_budget_tokens(changes["budget_tokens"])
            if "budget_cost" in changes and changes["budget_cost"] is not None:
                project["budget_cost"] = _clean_budget_cost(changes["budget_cost"])
            project["updated_at"] = utc_now_iso()
            self._write(project)
            return project

    def delete(self, project_id: str) -> bool:
        """Delete both the new-layout and legacy project files."""

        with self._lock:
            try:
                new_path = self._path(project_id)
                legacy_path = self._legacy_path(project_id)
            except ProjectError:
                return False
            existed = False
            for path in (new_path, legacy_path):
                try:
                    if path.is_file():
                        path.unlink()
                        existed = True
                except OSError:
                    pass
            return existed

    def purge_memory_by_source_session(self, session_id: str) -> int:
        """Remove project memory entries whose ``source_session_id`` matches."""

        removed = 0
        if not session_id:
            return 0
        with self._lock:
            for summary in self.list():
                project_id = str(summary.get("id") or "")
                if not project_id:
                    continue
                try:
                    project = self._read(project_id)
                except (KeyError, ProjectError):
                    continue
                memory = [
                    item
                    for item in project.get("memory", [])
                    if item.get("source_session_id") != session_id
                ]
                if len(memory) == len(project.get("memory", [])):
                    continue
                removed += len(project.get("memory", [])) - len(memory)
                project["memory"] = memory
                project["updated_at"] = utc_now_iso()
                self._write(project)
        return removed

    # ------------------------------------------------------------------ memory
    def add_memory(
        self,
        project_id: str,
        *,
        text: str,
        tags: list[str] | None = None,
        source_session_id: str | None = None,
        max_chars: int = 2000,
    ) -> dict[str, Any]:
        clean_text = (text or "").strip()
        if not clean_text:
            raise ProjectError("memory text is required")
        if len(clean_text) > max_chars:
            clean_text = clean_text[:max_chars]
        item = MemoryItem(
            id=f"mem-{uuid.uuid4().hex[:10]}",
            text=clean_text,
            tags=_clean_tags(tags),
            source_session_id=source_session_id,
            created_at=utc_now_iso(),
        ).model_dump(mode="json")
        with self._lock:
            project = self._read(project_id)
            project.setdefault("memory", []).append(item)
            project["updated_at"] = utc_now_iso()
            self._write(project)
        return item

    def add_memory_if_absent(
        self,
        project_id: str,
        *,
        text: str,
        tags: list[str] | None = None,
        source_session_id: str | None = None,
        max_chars: int = 500,
    ) -> dict[str, Any] | None:
        clean_text = (text or "").strip()
        if not clean_text:
            return None
        if len(clean_text) > max_chars:
            clean_text = clean_text[: max(0, max_chars - 1)].rstrip() + "…"
        normalized = " ".join(clean_text.lower().split())
        with self._lock:
            try:
                project = self._read(project_id)
            except (KeyError, ProjectError):
                return None
            for existing in project.get("memory", []):
                if " ".join(str(existing.get("text", "")).lower().split()) == normalized:
                    return None
                if (
                    source_session_id
                    and existing.get("source_session_id") == source_session_id
                    and " ".join(str(existing.get("text", "")).lower().split())
                    == normalized
                ):
                    return None
            item = MemoryItem(
                id=f"mem-{uuid.uuid4().hex[:10]}",
                text=clean_text,
                tags=_clean_tags(tags),
                source_session_id=source_session_id,
                created_at=utc_now_iso(),
            ).model_dump(mode="json")
            project.setdefault("memory", []).append(item)
            project["updated_at"] = utc_now_iso()
            self._write(project)
            return item

    def list_memory(self, project_id: str) -> list[dict[str, Any]]:
        with self._lock:
            project = self._read(project_id)
            return list(project.get("memory", []))

    def delete_memory(self, project_id: str, memory_id: str) -> bool:
        with self._lock:
            project = self._read(project_id)
            memory = list(project.get("memory", []))
            remaining = [item for item in memory if item.get("id") != memory_id]
            if len(remaining) == len(memory):
                return False
            project["memory"] = remaining
            project["updated_at"] = utc_now_iso()
            self._write(project)
            return True

    # ------------------------------------------------------------------ public
    @staticmethod
    def public(project: dict[str, Any], *, include_memory: bool = False) -> dict[str, Any]:
        memory = list(project.get("memory", []))
        payload: dict[str, Any] = {
            "id": project["id"],
            "name": project.get("name", ""),
            "description": project.get("description", ""),
            "target_url": project.get("target_url", ""),
            "scope": list(project.get("scope", [])),
            "instructions": project.get("instructions", ""),
            "roe": dict(
                project.get("roe")
                or RoePolicy().model_dump(mode="json")
            ),
            "budget_tokens": int(project.get("budget_tokens") or 0),
            "budget_cost": float(project.get("budget_cost") or 0.0),
            "created_at": project.get("created_at"),
            "updated_at": project.get("updated_at"),
            "session_count": int(project.get("session_count") or 0),
            "last_session_id": project.get("last_session_id"),
            "memory_count": len(memory),
            "usage": {
                "total_tokens": 0,
                "total_cost": 0.0,
                "session_count": int(project.get("session_count") or 0),
                "running_sessions": 0,
            },
        }
        if include_memory:
            payload["memory"] = memory
        return payload
