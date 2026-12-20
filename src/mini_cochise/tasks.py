"""Task manifest loading and path validation (S2/S2.5)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .models import TaskManifest

TASKS_DIR = Path(__file__).resolve().parents[2] / "tasks"
_MANIFEST_ADAPTER = TypeAdapter(list[TaskManifest])


class ManifestError(ValueError):
    """Raised when tasks/manifest.json is missing, invalid or inconsistent."""


def resolve_task_path(tasks_dir: Path | str, relative_path: str) -> Path:
    """Resolve a manifest path, refusing absolute paths and escapes from tasks/."""

    root = Path(tasks_dir).resolve()
    candidate = Path(relative_path)
    if not relative_path or candidate.is_absolute():
        raise ManifestError(f"Path must be relative to tasks/: {relative_path!r}")
    resolved = (root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ManifestError(f"Path escapes tasks/: {relative_path!r}")
    return resolved


def load_tasks(tasks_dir: Path | str | None = None) -> list[TaskManifest]:
    """Load and validate all tasks in tasks/manifest.json."""

    root = Path(tasks_dir).resolve() if tasks_dir is not None else TASKS_DIR
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Manifest is not readable JSON: {manifest_path}") from exc
    if not isinstance(raw, list):
        raise ManifestError("Manifest must be a JSON array")
    try:
        tasks = _MANIFEST_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise ManifestError(f"Manifest validation failed: {exc}") from exc

    seen: set[str] = set()
    for task in tasks:
        if task.id in seen:
            raise ManifestError(f"Duplicate task id: {task.id}")
        seen.add(task.id)

    for task in tasks:
        if task.target is None:
            for label, relative_path in [("entry", task.entry)] + [
                ("material", material) for material in task.materials
            ]:
                path = resolve_task_path(root, relative_path)
                if not path.exists():
                    raise ManifestError(
                        f"Task {task.id} {label} path does not exist: {relative_path}"
                    )
        else:
            _validate_vm_target(task)
        verifier_path = resolve_task_path(root, task.verifier.file)
        if not verifier_path.is_file():
            raise ManifestError(
                f"Task {task.id} verifier file does not exist: {task.verifier.file}"
            )

    return tasks


def _validate_vm_target(task: TaskManifest) -> None:
    """Validate a VM task's target host/port/scope without touching local paths."""

    if task.target is None:
        return
    if not task.scope:
        raise ManifestError(f"Task {task.id} scope must not be empty for VM tasks")
    if not task.target.scope:
        raise ManifestError(
            f"Task {task.id} target.scope must not be empty for VM tasks"
        )
    if not task.target.host:
        raise ManifestError(f"Task {task.id} target.host must not be empty")
    if not 1 <= task.target.web_port <= 65535:
        raise ManifestError(
            f"Task {task.id} target.web_port must be between 1 and 65535"
        )


def load_task(task_id: str, tasks_dir: Path | str | None = None) -> TaskManifest:
    """Return one task by id, raising ManifestError when it is unknown."""

    for task in load_tasks(tasks_dir):
        if task.id == task_id:
            return task
    raise ManifestError(f"Task not found: {task_id}")
