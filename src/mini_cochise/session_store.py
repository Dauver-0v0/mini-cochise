"""Session metadata persistence under logs/workspace/sessions/{id}.json."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .storage import atomic_write_json, read_json


class SessionStore:
    def __init__(self, data_dir: Path | str) -> None:
        self.dir = Path(data_dir) / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @staticmethod
    def _safe_id(session_id: str) -> bool:
        return bool(session_id) and "/" not in session_id and "\\" not in session_id and ".." not in session_id

    def path_for(self, session_id: str) -> Path:
        if not self._safe_id(session_id):
            raise ValueError("invalid session id")
        return self.dir / f"{session_id}.json"

    def save(self, session_id: str, meta: dict[str, Any]) -> Path:
        path = self.path_for(session_id)
        with self._lock:
            atomic_write_json(path, meta)
        return path

    def load_all(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for path in sorted(self.dir.glob("*.json")):
                raw = read_json(path)
                if isinstance(raw, dict) and raw.get("id"):
                    items.append(raw)
            return items

    def delete(self, session_id: str) -> None:
        try:
            path = self.path_for(session_id)
        except ValueError:
            return
        try:
            path.unlink()
        except OSError:
            pass
