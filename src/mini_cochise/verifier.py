"""Deterministic local verifier. It never calls an LLM or any network service."""

from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from .models import StrictModel, TaskManifest, VerificationResult
from .tasks import TASKS_DIR, ManifestError, resolve_task_path

_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class Sha256VerifierData(StrictModel):
    algorithm: Literal["sha256"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _load_expected_digest(task: TaskManifest, tasks_dir: Path) -> str:
    if task.verifier.type != "sha256":
        raise ManifestError(f"Unsupported verifier type: {task.verifier.type}")
    spec_path = resolve_task_path(tasks_dir, task.verifier.file)
    if not spec_path.is_file():
        raise ManifestError(f"Verifier file does not exist: {task.verifier.file}")
    try:
        data = Sha256VerifierData.model_validate_json(spec_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        raise ManifestError(f"Invalid verifier file for task {task.id}") from exc
    if not _SHA256_HEX.fullmatch(data.sha256):
        raise ManifestError(f"Invalid verifier digest for task {task.id}")
    return data.sha256


def verify(
    task: TaskManifest,
    candidate: str,
    tasks_dir: Path | str | None = None,
) -> VerificationResult:
    """Compare SHA-256(candidate) against the task's private digest."""

    root = Path(tasks_dir).resolve() if tasks_dir is not None else TASKS_DIR
    expected = _load_expected_digest(task, root)
    if not isinstance(candidate, str):
        return VerificationResult(status="rejected", reason="candidate must be a string")
    normalized = candidate.strip()
    if not normalized:
        return VerificationResult(status="rejected", reason="empty candidate")
    actual = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    if hmac.compare_digest(actual, expected):
        return VerificationResult(status="accepted", reason="sha256 match")
    return VerificationResult(status="rejected", reason="sha256 mismatch")
