"""Legacy (0.6.1) → project-scoped (0.6.2) data directory migration.

Only files that can be attributed to a known project are migrated:

* legacy project files ``workspace/projects/<pid>.json``
  → ``projects/<pid>/project.json``
* legacy session metadata ``workspace/sessions/<sid>.json`` for sessions that
  belong to a known project → ``projects/<pid>/sessions/<sid>.json``
* the session's legacy JSONL log and run directory (KB / compression)
  → ``projects/<pid>/sessions/<sid>.jsonl`` and ``.../<sid>/``
* legacy reports under ``workspace/reports`` whose key matches a session id
  (with a project) or ``project-<pid>`` for a known project.

Existing targets with identical content are skipped (in ``move`` mode the
duplicate legacy source is removed); differing targets are reported as
conflicts and never overwritten. Unattributable files are skipped.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .layout import DataLayout, count_legacy, is_safe_id, is_within
from .storage import atomic_write_json, read_json, utc_now_iso

MIGRATION_REPORT_NAME = "migration-report.json"


def migration_status(data_root: Path | str) -> dict[str, Any]:
    """Summary used by ``GET /api/storage``."""

    counts = count_legacy(data_root)
    # Pending work requires legacy project / session files (metadata or logs);
    # a stray legacy report alone is not advertised as a pending migration.
    available = bool(
        counts.get("legacy_projects", 0)
        or counts.get("legacy_sessions", 0)
        or counts.get("legacy_logs", 0)
    )
    return {"available": bool(available), **counts}


def migration_report_path(data_root: Path | str) -> Path:
    return DataLayout(data_root).root / MIGRATION_REPORT_NAME


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _same_content(source: Path, target: Path) -> bool:
    if source.is_dir() or target.is_dir():
        if not (source.is_dir() and target.is_dir()):
            return False
        source_files = sorted(
            p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
        )
        target_files = sorted(
            p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()
        )
        if source_files != target_files:
            return False
        for relative in source_files:
            if not _same_content(source / relative, target / relative):
                return False
        return True
    if source.suffix.lower() == ".json" or target.suffix.lower() == ".json":
        source_raw = read_json(source)
        target_raw = read_json(target)
        if source_raw is not None and target_raw is not None:
            return source_raw == target_raw
    try:
        if source.stat().st_size != target.stat().st_size:
            return False
        with source.open("rb") as left, target.open("rb") as right:
            while True:
                a = left.read(1024 * 1024)
                b = right.read(1024 * 1024)
                if a != b:
                    return False
                if not a:
                    return True
    except OSError:
        return False


def _remove_source(source: Path) -> None:
    if source.is_dir() and not source.is_symlink():
        shutil.rmtree(source)
    else:
        source.unlink()


def migrate_data(
    data_root: Path | str,
    *,
    dry_run: bool = True,
    mode: str = "copy",
) -> dict[str, Any]:
    """Migrate legacy data under ``data_root`` according to the 0.6.2 contract."""

    if mode not in {"copy", "move"}:
        raise ValueError("mode must be one of: copy, move")
    layout = DataLayout(data_root)
    root = layout.root
    copied: list[str] = []
    skipped: list[str] = []
    conflicts: list[str] = []
    errors: list[dict[str, str]] = []
    scanned = 0
    items: list[dict[str, Any]] = []

    if not root.exists():
        return _result(dry_run, mode, copied, skipped, conflicts, errors, scanned)

    # ------------------------------------------------------------------ inventory
    known_projects: set[str] = set()
    legacy_project_entries: list[tuple[Path, str | None]] = []
    if layout.projects_root.is_dir():
        for project_file in sorted(layout.projects_root.glob("*/project.json")):
            raw = read_json(project_file)
            project_id = raw.get("id") if isinstance(raw, dict) else None
            if is_safe_id(project_id) and project_file.parent.name == project_id:
                known_projects.add(str(project_id))
    if layout.legacy_projects_dir.is_dir():
        for path in sorted(layout.legacy_projects_dir.glob("*.json")):
            if not path.is_file():
                continue
            raw = read_json(path)
            pid = raw.get("id") if isinstance(raw, dict) else None
            if not is_safe_id(pid):
                pid = None
            legacy_project_entries.append((path, str(pid) if pid else None))
            if pid:
                known_projects.add(str(pid))

    # Session → project mapping from new and legacy metadata.
    session_projects: dict[str, str] = {}
    legacy_meta_entries: list[tuple[Path, str | None, str | None]] = []
    if layout.projects_root.is_dir():
        for sessions_dir in sorted(layout.projects_root.glob("*/sessions")):
            if not sessions_dir.is_dir():
                continue
            project_guess = sessions_dir.parent.name
            for path in sorted(sessions_dir.glob("*.json")):
                raw = read_json(path)
                if not isinstance(raw, dict):
                    continue
                sid = raw.get("id") or path.stem
                pid = raw.get("project_id") or project_guess
                if is_safe_id(sid) and is_safe_id(pid) and path.stem == str(sid):
                    session_projects.setdefault(str(sid), str(pid))
    if layout.legacy_meta_dir.is_dir():
        for path in sorted(layout.legacy_meta_dir.glob("*.json")):
            if not path.is_file():
                continue
            raw = read_json(path)
            if not isinstance(raw, dict):
                legacy_meta_entries.append((path, None, None))
                continue
            sid = raw.get("id")
            pid = raw.get("project_id")
            sid_valid = isinstance(sid, str) and is_safe_id(sid) and path.stem == sid
            pid_valid = isinstance(pid, str) and is_safe_id(pid)
            legacy_meta_entries.append(
                (
                    path,
                    str(sid) if sid_valid else None,
                    str(pid) if pid_valid else None,
                )
            )
            if sid_valid and pid_valid:
                session_projects[str(sid)] = str(pid)
    # Sessions already present in the new layout (for partial migrations).
    new_layout_sessions: set[str] = set()
    if layout.projects_root.is_dir():
        for sessions_dir in layout.projects_root.glob("*/sessions"):
            if not sessions_dir.is_dir():
                continue
            project_id = sessions_dir.parent.name
            for path in sessions_dir.glob("*.json"):
                if is_safe_id(path.stem) and project_id in known_projects:
                    new_layout_sessions.add(path.stem)

    # ------------------------------------------------------------------ plan items
    for path, project_id in legacy_project_entries:
        scanned += 1
        if not project_id or not is_safe_id(project_id):
            skipped.append(_rel(root, path))
            continue
        items.append(
            {"src": path, "dst": layout.project_file(project_id)}
        )

    planned_sessions: set[str] = set()
    for path, sid, pid in legacy_meta_entries:
        scanned += 1
        if not sid or not pid or pid not in known_projects:
            skipped.append(_rel(root, path))
            continue
        session_projects[sid] = pid
        if sid in planned_sessions:
            skipped.append(_rel(root, path))
            continue
        planned_sessions.add(sid)
        items.append(
            {"src": path, "dst": layout.project_session_meta(pid, sid)}
        )

    project_session_ids = {
        sid
        for sid, pid in session_projects.items()
        if pid in known_projects and (sid in planned_sessions or sid in new_layout_sessions)
    }

    # Legacy JSONL logs and run directories.
    migrated_children: set[str] = set()
    if layout.legacy_log_dir.is_dir():
        for child in sorted(layout.legacy_log_dir.iterdir(), key=lambda p: p.name):
            if child.is_file() and child.suffix == ".jsonl":
                scanned += 1
                sid = child.stem
                if sid in project_session_ids and is_safe_id(sid):
                    pid = session_projects[sid]
                    items.append(
                        {
                            "src": child,
                            "dst": layout.project_session_log(pid, sid),
                        }
                    )
                    migrated_children.add(child.name)
                else:
                    skipped.append(_rel(root, child))
            elif child.is_dir():
                scanned += 1
                sid = child.name
                if sid in project_session_ids and is_safe_id(sid):
                    pid = session_projects[sid]
                    items.append(
                        {
                            "src": child,
                            "dst": layout.project_session_run_dir(pid, sid),
                        }
                    )
                    migrated_children.add(child.name)
                else:
                    skipped.append(_rel(root, child))

    # Legacy reports.
    if layout.legacy_reports_dir.is_dir():
        for path in sorted(layout.legacy_reports_dir.iterdir(), key=lambda p: p.name):
            scanned += 1
            if not path.is_file():
                skipped.append(_rel(root, path))
                continue
            key = path.stem
            pid: str | None = None
            if key.startswith("project-"):
                candidate = key[len("project-") :]
                if candidate in known_projects:
                    pid = candidate
            elif key in session_projects and session_projects[key] in known_projects:
                pid = session_projects[key]
            if not pid:
                skipped.append(_rel(root, path))
                continue
            items.append(
                {
                    "src": path,
                    "dst": layout.project_reports_dir(pid) / path.name,
                }
            )

    # ------------------------------------------------------------------ execute
    for item in items:
        source: Path = item["src"]
        target: Path = item["dst"]
        label = _rel(root, source)
        try:
            if not is_within(root, source):
                errors.append({"path": label, "error": "source escapes data directory"})
                continue
            source_resolved = source.resolve()
            try:
                target.relative_to(root)
            except ValueError:
                errors.append({"path": label, "error": "target escapes data directory"})
                continue
            if target.exists() or target.is_symlink():
                if _same_content(source_resolved, target):
                    skipped.append(label)
                    if mode == "move" and not dry_run and source_resolved != target.resolve():
                        try:
                            _remove_source(source_resolved)
                        except OSError as exc:
                            errors.append({"path": label, "error": str(exc)})
                else:
                    conflicts.append(label)
                continue
            if dry_run:
                copied.append(label)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if source_resolved.is_dir() and not source_resolved.is_symlink():
                shutil.copytree(source_resolved, target)
            else:
                shutil.copy2(source_resolved, target)
            if mode == "move":
                try:
                    _remove_source(source_resolved)
                except OSError as exc:
                    errors.append({"path": label, "error": str(exc)})
            copied.append(label)
        except (OSError, ValueError) as exc:
            errors.append({"path": label, "error": str(exc)})

    result = _result(
        dry_run, mode, copied, skipped, conflicts, errors, scanned
    )
    if not dry_run:
        try:
            atomic_write_json(
                migration_report_path(root),
                {**result, "generated_at": utc_now_iso()},
            )
        except OSError:
            pass
    return result


def _result(
    dry_run: bool,
    mode: str,
    copied: list[str],
    skipped: list[str],
    conflicts: list[str],
    errors: list[dict[str, str]],
    scanned: int,
) -> dict[str, Any]:
    return {
        "dry_run": bool(dry_run),
        "mode": mode,
        "copied": copied,
        "skipped": skipped,
        "conflicts": conflicts,
        "errors": errors,
        "scanned": scanned,
        "restart_required": True,
    }
