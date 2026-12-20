"""Session metadata persistence (0.6.2 project-scoped layout + legacy fallback).

Project sessions store metadata at
``<data_dir>/projects/<project_id>/sessions/<session_id>.json``;
sessions without a project keep using the legacy location
``<data_dir>/workspace/sessions/<session_id>.json``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .layout import DataLayout, is_safe_id
from .storage import atomic_write_json, read_json


class SessionStore:
    def __init__(self, data_dir: Path | str) -> None:
        # ``data_dir`` is the global data directory.
        self.data_root = Path(data_dir)
        self.layout = DataLayout(self.data_root)
        # Legacy metadata directory (kept for backwards-compatible attribute use).
        self.dir = self.layout.legacy_meta_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @staticmethod
    def _safe_id(session_id: str) -> bool:
        return is_safe_id(session_id)

    def _new_candidates(self, session_id: str) -> list[Path]:
        """Every project-scoped metadata path for this session id."""

        candidates: list[Path] = []
        projects_root = self.layout.projects_root
        if not projects_root.is_dir():
            return candidates
        for project_dir in sorted(projects_root.iterdir()):
            if not project_dir.is_dir():
                continue
            candidate = project_dir / "sessions" / f"{session_id}.json"
            if candidate.is_file():
                candidates.append(candidate)
        return candidates

    def path_for(self, session_id: str, project_id: str | None = None) -> Path:
        if not self._safe_id(session_id):
            raise ValueError("invalid session id")
        return self.layout.session_meta_path(session_id, project_id)

    def existing_path(
        self, session_id: str, project_id: str | None = None
    ) -> Path | None:
        if self._safe_id(session_id):
            for candidate in self.layout.session_meta_candidates(session_id, project_id):
                if candidate.is_file():
                    return candidate
        return None

    def save(
        self,
        session_id: str,
        meta: dict[str, Any],
        project_id: str | None = None,
    ) -> Path:
        """Write metadata to the new layout when the session belongs to a project."""

        effective_project = project_id
        if effective_project is None:
            raw_project = meta.get("project_id")
            if isinstance(raw_project, str) and raw_project:
                effective_project = raw_project
        path = self.path_for(session_id, effective_project)
        with self._lock:
            atomic_write_json(path, meta)
        return path

    def load_all(self) -> list[dict[str, Any]]:
        """Load new-layout metadata first (wins on duplicate ids), then legacy."""

        with self._lock:
            items: list[dict[str, Any]] = []
            seen: set[str] = set()
            paths: list[Path] = []
            if self.layout.projects_root.is_dir():
                for project_dir in sorted(self.layout.projects_root.iterdir()):
                    if not project_dir.is_dir():
                        continue
                    sessions_dir = project_dir / "sessions"
                    if sessions_dir.is_dir():
                        paths.extend(sorted(sessions_dir.glob("*.json")))
            if self.layout.legacy_meta_dir.is_dir():
                paths.extend(sorted(self.layout.legacy_meta_dir.glob("*.json")))
            for path in paths:
                raw = read_json(path)
                if not isinstance(raw, dict) or not raw.get("id"):
                    continue
                session_id = str(raw["id"])
                if session_id in seen:
                    continue
                # Metadata must live in the directory that matches its id.
                if path.stem != session_id or not is_safe_id(session_id):
                    continue
                seen.add(session_id)
                items.append(raw)
            return items

    def delete(self, session_id: str, project_id: str | None = None) -> None:
        if not self._safe_id(session_id):
            return
        paths: list[Path] = [self.layout.legacy_session_meta(session_id)]
        if project_id and is_safe_id(project_id):
            paths.append(self.layout.project_session_meta(project_id, session_id))
        paths.extend(self._new_candidates(session_id))
        seen: set[Path] = set()
        for path in paths:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass
