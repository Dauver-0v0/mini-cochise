"""Project workspace persistence (target, scope, instructions, RoE, memory)."""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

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
    """Thread-safe JSON-file backed project store."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "projects"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, project_id: str) -> Path:
        if not project_id or "/" in project_id or "\\" in project_id or ".." in project_id:
            raise ProjectError("invalid project id")
        return self.dir / f"{project_id}.json"

    def _read(self, project_id: str) -> dict[str, Any]:
        path = self._path(project_id)
        raw = read_json(path)
        if not isinstance(raw, dict):
            raise KeyError(project_id)
        raw.setdefault("description", "")
        raw.setdefault("target_url", "")
        raw.setdefault("scope", [])
        raw.setdefault("instructions", "")
        raw.setdefault("roe", {})
        raw.setdefault("memory", [])
        raw.setdefault("created_at", utc_now_iso())
        raw.setdefault("updated_at", raw["created_at"])
        return raw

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
            for path in self.dir.glob("*.json"):
                raw = read_json(path)
                if isinstance(raw, dict) and raw.get("id"):
                    raw.setdefault("description", "")
                    raw.setdefault("target_url", "")
                    raw.setdefault("scope", [])
                    raw.setdefault("instructions", "")
                    raw.setdefault("roe", {})
                    raw.setdefault("memory", [])
                    raw.setdefault("created_at", utc_now_iso())
                    raw.setdefault("updated_at", raw["created_at"])
                    projects.append(raw)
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
            project["updated_at"] = utc_now_iso()
            self._write(project)
            return project

    def delete(self, project_id: str) -> bool:
        with self._lock:
            try:
                path = self._path(project_id)
            except ProjectError:
                return False
            if not path.is_file():
                return False
            path.unlink()
            return True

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
            "created_at": project.get("created_at"),
            "updated_at": project.get("updated_at"),
            "session_count": int(project.get("session_count") or 0),
            "last_session_id": project.get("last_session_id"),
            "memory_count": len(memory),
        }
        if include_memory:
            payload["memory"] = memory
        return payload
