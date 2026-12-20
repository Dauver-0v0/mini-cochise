"""Shared persistence and redaction helpers for the 0.5.0 workspace."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TOKEN_RE = re.compile(r"\b(?:cmd|lfi|upl|audit|proof_db)_[0-9a-f]{8,}\b", re.I)
_SENSITIVE_KEYS = {
    "proof",
    "token",
    "password",
    "passwd",
    "pwd",
    "secret",
    "api_key",
    "apikey",
    "access_proof",
    "audit_token",
    "authorization",
    "cookie",
    "set-cookie",
}
_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization|cookie|set-cookie|proof|access_proof|audit_token)\b"
    r"(\s*[:=]\s*)([\"']?)([^\s,;\"'}\]]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{8,}")
_KEY_SHAPE_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{12,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9\-]{10,}|AIza[0-9A-Za-z\-_]{20,})\b"
)
_WRITE_LOCKS: dict[str, threading.RLock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve()) if path.exists() else str(path.absolute())
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _WRITE_LOCKS[key] = lock
        return lock


def atomic_write_text(path: Path | str, text: str) -> None:
    """Write text atomically (temp file in the same directory + os.replace)."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = _lock_for(target)
    with lock:
        temp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with temp.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(temp, target)
        finally:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass


def atomic_write_json(path: Path | str, data: Any) -> None:
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
    )


def read_json(path: Path | str, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def redact_text(text: str, extra_secrets: tuple[str, ...] | list[str] = ()) -> str:
    """Mask credentials, tokens and API keys in free-form text."""

    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""
    result = text
    for secret in extra_secrets or ():
        if isinstance(secret, str) and len(secret) >= 4:
            result = result.replace(secret, "[REDACTED]")
    result = _TOKEN_RE.sub("<redacted-token>", result)
    result = _BEARER_RE.sub(r"\1[REDACTED]", result)
    result = _KEY_SHAPE_RE.sub("[REDACTED]", result)
    result = _KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}<redacted>", result)
    return result


def redact_value(value: Any, extra_secrets: tuple[str, ...] | list[str] = ()) -> Any:
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SENSITIVE_KEYS:
                clean[key] = "<redacted>"
            else:
                clean[key] = redact_value(item, extra_secrets)
        return clean
    if isinstance(value, list):
        return [redact_value(item, extra_secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, extra_secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, extra_secrets)
    return value


def secret_values_from_env() -> list[str]:
    values: list[str] = []
    for name in ("LITELLM_API_KEY", "GITHUB_TOKEN"):
        raw = os.environ.get(name, "").strip()
        if len(raw) >= 8 and raw != "your-key":
            values.append(raw)
    return values
