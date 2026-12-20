"""Configurable data-directory resolution (0.6.0).

Resolution order at import time:

1. Environment variable ``MINI_COCHISE_DATA_DIR``
2. ``data_dir`` in ``configs/storage.json``
3. Default ``<PROJECT_ROOT>/logs``

Relative paths are resolved against the project root. Changes made through the
storage API take effect after the backend restarts.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from .storage import atomic_write_json, read_json

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "logs"
STORAGE_CONFIG_PATH = PROJECT_ROOT / "configs" / "storage.json"
ENV_VAR = "MINI_COCHISE_DATA_DIR"

StorageSource = Literal["env", "config", "default"]


class StorageError(ValueError):
    """Invalid storage configuration update (carries a machine-readable code)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_data_dir(value: str, root: Path | str | None = None) -> Path:
    """Resolve a configured data directory against the project root."""

    base = Path(root) if root is not None else PROJECT_ROOT
    candidate = Path(str(value)).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return candidate.resolve()


def project_relative(path: Path | str, root: Path | str | None = None) -> str:
    base = Path(root).resolve() if root is not None else PROJECT_ROOT.resolve()
    try:
        return Path(path).resolve().relative_to(base).as_posix()
    except ValueError:
        return str(path)


def read_config_data_dir(config_path: Path | str | None = None) -> str | None:
    path = Path(config_path) if config_path is not None else STORAGE_CONFIG_PATH
    raw = read_json(path, {})
    if isinstance(raw, dict):
        value = raw.get("data_dir")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resolve_storage_config(
    *,
    env: Mapping[str, str] | None = None,
    config_path: Path | str | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Compute the effective data directory for the given environment/config."""

    base = Path(root) if root is not None else PROJECT_ROOT
    cfg_path = Path(config_path) if config_path is not None else STORAGE_CONFIG_PATH
    env_map = os.environ if env is None else env
    raw_env = str(env_map.get(ENV_VAR) or "").strip()
    if raw_env:
        data_dir, resolved, source = raw_env, resolve_data_dir(raw_env, base), "env"
    else:
        cfg_value = read_config_data_dir(cfg_path)
        if cfg_value:
            data_dir, resolved, source = (
                cfg_value,
                resolve_data_dir(cfg_value, base),
                "config",
            )
        else:
            data_dir, resolved, source = (
                "logs",
                resolve_data_dir("logs", base),
                "default",
            )
    return {
        "data_dir": data_dir,
        "resolved_path": resolved,
        "source": source,
        "config_path": cfg_path,
        "default_path": resolve_data_dir("logs", base),
    }


# Resolved once at import time. Restart the backend after changing storage config.
_INITIAL = resolve_storage_config()
DATA_DIR_SETTING: str = str(_INITIAL["data_dir"])
DATA_DIR: Path = _INITIAL["resolved_path"]
DATA_DIR_SOURCE: StorageSource = _INITIAL["source"]  # type: ignore[assignment]
DEFAULT_RESOLVED: Path = _INITIAL["default_path"]

SESSION_LOG_DIR: Path = DATA_DIR / "sessions"
WORKSPACE_DIR: Path = DATA_DIR / "workspace"
UI_SETTINGS_PATH: Path = DATA_DIR / "ui_settings.json"
ASSET_REGISTRY_PATH: Path = DATA_DIR / "assets.sqlite3"
LAB_LOG_PATH: Path = DATA_DIR / "lab.jsonl"


def storage_info() -> dict[str, Any]:
    """Current (import-time) storage view plus whether a restart is pending."""

    live = resolve_storage_config()
    restart_required = (
        live["resolved_path"] != DATA_DIR
        or live["source"] != DATA_DIR_SOURCE
        or str(live["data_dir"]) != DATA_DIR_SETTING
    )
    return {
        "data_dir": DATA_DIR_SETTING,
        "resolved_path": str(DATA_DIR),
        "default_path": str(DEFAULT_RESOLVED),
        "source": DATA_DIR_SOURCE,
        "config_path": project_relative(STORAGE_CONFIG_PATH),
        "executable": sys.executable,
        "restart_required": bool(restart_required),
    }


def update_storage_setting(
    data_dir: str,
    *,
    env: Mapping[str, str] | None = None,
    config_path: Path | str | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Persist a new data_dir to configs/storage.json (``""`` restores default)."""

    env_map = os.environ if env is None else env
    if str(env_map.get(ENV_VAR) or "").strip() or DATA_DIR_SOURCE == "env":
        raise StorageError(
            "env_override",
            "环境变量 MINI_COCHISE_DATA_DIR 已覆盖数据目录，请修改或移除该环境变量后重启后端",
        )
    raw = data_dir.strip() if isinstance(data_dir, str) else ""
    if "\x00" in raw:
        raise StorageError("invalid_data_dir", "data_dir 不能包含空字符")
    base = Path(root) if root is not None else PROJECT_ROOT
    cfg_path = Path(config_path) if config_path is not None else STORAGE_CONFIG_PATH
    existing = read_json(cfg_path, {})
    config = dict(existing) if isinstance(existing, dict) else {}
    if not raw:
        if cfg_path.exists():
            config.pop("data_dir", None)
            if config:
                atomic_write_json(cfg_path, config)
            else:
                try:
                    cfg_path.unlink()
                except OSError:
                    pass
        return {
            "data_dir": "logs",
            "resolved_path": str(resolve_data_dir("logs", base)),
            "source": "default",
            "config_path": project_relative(cfg_path, base),
            "restart_required": True,
            "message": "已恢复默认数据目录，重启后端后生效",
        }
    config["data_dir"] = raw
    atomic_write_json(cfg_path, config)
    return {
        "data_dir": raw,
        "resolved_path": str(resolve_data_dir(raw, base)),
        "source": "config",
        "config_path": project_relative(cfg_path, base),
        "restart_required": True,
        "message": "数据目录已保存，重启后端后生效",
    }
