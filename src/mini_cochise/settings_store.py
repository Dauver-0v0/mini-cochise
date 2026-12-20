"""Provider / role settings and secret storage (0.5.0 model management)."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import SecretStr

from .llm_client import (
    LLMConfig,
    LLMConfigurationError,
    RoleLLMConfig,
    _sanitize_no_proxy,
)
from .storage import (
    atomic_write_json,
    read_json,
    redact_text,
    restrict_file_permissions,
    secret_values_from_env,
    utc_now_iso,
)

RoleName = Literal["planner", "executor", "compressor"]
ROLES: tuple[RoleName, ...] = ("planner", "executor", "compressor")
BUILTIN_TOOL_NAMES: tuple[str, ...] = (
    "run_shell",
    "read_file",
    "http_request",
    "submit_proof",
)
_API_STYLES = ("openai", "litellm")
BUDGET_FIELDS = (
    "max_planner_rounds",
    "max_executor_steps",
    "max_total_steps",
    "max_run_tokens",
    "max_run_seconds",
    "compression_token_threshold",
    "compression_interval_rounds",
)
_INT_BUDGET_FIELDS = {
    "max_planner_rounds",
    "max_executor_steps",
    "max_total_steps",
    "max_run_tokens",
    "compression_token_threshold",
    "compression_interval_rounds",
}


class SettingsError(ValueError):
    """Invalid settings or provider payload."""


def _clean_base_url(value: str) -> str:
    raw = (value or "").strip().rstrip("/")
    if not raw:
        raise SettingsError("base_url is required")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SettingsError("base_url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise SettingsError("base_url must not contain credentials")
    try:
        parsed.port
    except ValueError as exc:
        raise SettingsError("base_url contains an invalid port") from exc
    return raw


def _clean_models(models: Any) -> list[str]:
    if not isinstance(models, list):
        raise SettingsError("models must be a list of model names")
    cleaned: list[str] = []
    for item in models:
        if not isinstance(item, str) or not item.strip():
            raise SettingsError("models items must be non-empty strings")
        name = item.strip()
        if name not in cleaned:
            cleaned.append(name)
    if not cleaned:
        raise SettingsError("models must contain at least one model")
    return cleaned


def _api_key_hint(key: str) -> str:
    if not key:
        return ""
    return "…" + key[-4:] if len(key) >= 4 else "…"


def _default_settings() -> dict[str, Any]:
    return {
        "providers": [],
        "roles": {
            role: {"provider_id": None, "model": None} for role in ROLES
        },
        "font_scale": 1.0,
        "approval_default": False,
        "budgets": {},
        "default_mode": None,
        "disabled_builtin_tools": [],
    }


def _call_model_name(model: str, base_url: str | None, api_style: str) -> str:
    if api_style == "openai" and base_url and "/" not in model:
        return f"openai/{model}"
    return model


class SettingsStore:
    """Persists non-secret settings in settings.json and API keys in secrets.json."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        completion_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_dir / "settings.json"
        self.secrets_path = self.data_dir / "secrets.json"
        self.completion_fn = completion_fn
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ storage
    def _load(self) -> dict[str, Any]:
        raw = read_json(self.settings_path, {})
        settings = _default_settings()
        if not isinstance(raw, dict):
            return settings
        providers = raw.get("providers")
        if isinstance(providers, list):
            settings["providers"] = [p for p in providers if isinstance(p, dict) and p.get("id")]
        roles = raw.get("roles")
        if isinstance(roles, dict):
            for role in ROLES:
                item = roles.get(role)
                if isinstance(item, dict):
                    settings["roles"][role] = {
                        "provider_id": item.get("provider_id") or None,
                        "model": item.get("model") or None,
                    }
        font_scale = raw.get("font_scale")
        if isinstance(font_scale, (int, float)) and not isinstance(font_scale, bool):
            settings["font_scale"] = min(1.25, max(0.9, float(font_scale)))
        settings["approval_default"] = bool(raw.get("approval_default", False))
        budgets = raw.get("budgets")
        if isinstance(budgets, dict):
            settings["budgets"] = {
                key: value
                for key, value in budgets.items()
                if key in BUDGET_FIELDS and isinstance(value, (int, float)) and not isinstance(value, bool)
            }
        default_mode = raw.get("default_mode")
        if default_mode in {"mock", "live"}:
            settings["default_mode"] = default_mode
        disabled = raw.get("disabled_builtin_tools")
        if isinstance(disabled, list):
            cleaned: set[str] = set()
            for item in disabled:
                if isinstance(item, str) and item.strip() in BUILTIN_TOOL_NAMES:
                    cleaned.add(item.strip())
            settings["disabled_builtin_tools"] = [
                name for name in BUILTIN_TOOL_NAMES if name in cleaned
            ]
        return settings

    def _save(self, settings: dict[str, Any]) -> None:
        atomic_write_json(self.settings_path, settings)

    def _load_secrets(self) -> dict[str, str]:
        raw = read_json(self.secrets_path, {})
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): str(value)
            for key, value in raw.items()
            if isinstance(value, str) and value.strip()
        }

    def _save_secrets(self, secrets: dict[str, str]) -> None:
        atomic_write_json(self.secrets_path, secrets)
        restrict_file_permissions(self.secrets_path)

    # ------------------------------------------------------------------ generic secrets (0.6.2)
    def get_secret(self, key: str) -> str:
        """Read one stored secret value (never exposed through the API)."""

        with self._lock:
            return self._load_secrets().get(str(key), "")

    def set_secret(self, key: str, value: str) -> None:
        key = str(key)
        text = str(value)
        with self._lock:
            secrets = self._load_secrets()
            if text == "":
                secrets.pop(key, None)
            else:
                secrets[key] = text
            self._save_secrets(secrets)

    def delete_secret(self, key: str) -> bool:
        key = str(key)
        with self._lock:
            secrets = self._load_secrets()
            if key not in secrets:
                return False
            secrets.pop(key, None)
            self._save_secrets(secrets)
            return True

    def secrets_with_prefix(self, prefix: str) -> dict[str, str]:
        prefix = str(prefix)
        with self._lock:
            secrets = self._load_secrets()
        return {
            key: value for key, value in secrets.items() if key.startswith(prefix)
        }

    def replace_secrets_with_prefix(
        self, prefix: str, values: dict[str, str]
    ) -> None:
        """Replace every secret under ``prefix`` with ``values`` (key -> value)."""

        prefix = str(prefix)
        with self._lock:
            secrets = self._load_secrets()
            for key in [key for key in secrets if key.startswith(prefix)]:
                secrets.pop(key, None)
            for key, value in values.items():
                text = str(value)
                if text != "":
                    secrets[f"{prefix}{key}"] = text
            self._save_secrets(secrets)

    def _public_provider(
        self, provider: dict[str, Any], secrets: dict[str, str]
    ) -> dict[str, Any]:
        key = secrets.get(str(provider.get("id")), "")
        return {
            "id": provider.get("id"),
            "name": provider.get("name", ""),
            "base_url": provider.get("base_url", ""),
            "api_style": provider.get("api_style", "openai"),
            "api_key_set": bool(key),
            "api_key_hint": _api_key_hint(key),
            "models": list(provider.get("models", [])),
            "default_model": provider.get("default_model", ""),
            "created_at": provider.get("created_at"),
            "updated_at": provider.get("updated_at"),
        }

    # ------------------------------------------------------------------ providers
    def list_providers(self) -> list[dict[str, Any]]:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            return [
                self._public_provider(provider, secrets)
                for provider in settings["providers"]
            ]

    def get_provider(self, provider_id: str) -> dict[str, Any]:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            for provider in settings["providers"]:
                if provider.get("id") == provider_id:
                    return self._public_provider(provider, secrets)
        raise KeyError(provider_id)

    def _stored_provider(self, settings: dict[str, Any], provider_id: str) -> dict[str, Any]:
        for provider in settings["providers"]:
            if provider.get("id") == provider_id:
                return provider
        raise KeyError(provider_id)

    def create_provider(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str = "",
        models: list[str],
        api_style: str = "openai",
        default_model: str | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not clean_name:
            raise SettingsError("name is required")
        if len(clean_name) > 120:
            raise SettingsError("name must be at most 120 characters")
        if api_style not in _API_STYLES:
            raise SettingsError("api_style must be 'openai' or 'litellm'")
        clean_models = _clean_models(models)
        if default_model is None or str(default_model).strip() == "":
            chosen_default = clean_models[0]
        else:
            chosen_default = str(default_model).strip()
            if chosen_default not in clean_models:
                raise SettingsError("default_model must be one of models")
        now = utc_now_iso()
        provider = {
            "id": f"prov-{uuid.uuid4().hex[:10]}",
            "name": clean_name,
            "base_url": _clean_base_url(base_url),
            "api_style": api_style,
            "models": clean_models,
            "default_model": chosen_default,
            "created_at": now,
            "updated_at": now,
        }
        key = (api_key or "").strip()
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            settings["providers"].append(provider)
            if key:
                secrets[provider["id"]] = key
            self._save(settings)
            self._save_secrets(secrets)
            return self._public_provider(provider, secrets)

    def update_provider(
        self,
        provider_id: str,
        *,
        name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        models: list[str] | None = None,
        api_style: str | None = None,
        default_model: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            provider = self._stored_provider(settings, provider_id)
            if name is not None:
                clean_name = str(name).strip()
                if not clean_name:
                    raise SettingsError("name must not be empty")
                if len(clean_name) > 120:
                    raise SettingsError("name must be at most 120 characters")
                provider["name"] = clean_name
            if base_url is not None:
                provider["base_url"] = _clean_base_url(base_url)
            if api_style is not None:
                if api_style not in _API_STYLES:
                    raise SettingsError("api_style must be 'openai' or 'litellm'")
                provider["api_style"] = api_style
            if models is not None:
                clean_models = _clean_models(models)
                provider["models"] = clean_models
                if provider.get("default_model") not in clean_models:
                    provider["default_model"] = clean_models[0]
            if default_model is not None and str(default_model).strip():
                chosen = str(default_model).strip()
                if chosen not in provider.get("models", []):
                    raise SettingsError("default_model must be one of models")
                provider["default_model"] = chosen
            provider["updated_at"] = utc_now_iso()
            if api_key is not None and str(api_key).strip():
                secrets[provider_id] = str(api_key).strip()
            self._save(settings)
            self._save_secrets(secrets)
            return self._public_provider(provider, secrets)

    def delete_provider(self, provider_id: str) -> bool:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            remaining = [
                provider
                for provider in settings["providers"]
                if provider.get("id") != provider_id
            ]
            if len(remaining) == len(settings["providers"]):
                raise KeyError(provider_id)
            settings["providers"] = remaining
            secrets.pop(provider_id, None)
            for role in ROLES:
                assignment = settings["roles"].get(role) or {}
                if assignment.get("provider_id") == provider_id:
                    settings["roles"][role] = {"provider_id": None, "model": None}
            self._save(settings)
            self._save_secrets(secrets)
            return True

    # ------------------------------------------------------------------ connection test
    def test_provider(
        self,
        provider_id: str,
        *,
        model: str | None = None,
        completion_fn: Callable[..., Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
            provider = dict(self._stored_provider(settings, provider_id))
            api_key = secrets.get(provider_id, "")
        chosen_model = (model or provider.get("default_model") or "").strip()
        if not chosen_model:
            chosen_model = (provider.get("models") or [""])[0]
        call_model = _call_model_name(
            chosen_model, provider.get("base_url"), provider.get("api_style", "openai")
        )
        kwargs: dict[str, Any] = {
            "model": call_model,
            "messages": [{"role": "user", "content": "ping"}],
            "api_key": api_key or "not-needed",
            "temperature": 0.0,
            "max_tokens": 5,
            "base_url": provider.get("base_url"),
        }
        fn = completion_fn or self.completion_fn
        started = time.perf_counter()
        try:
            _sanitize_no_proxy()
            if fn is None:
                import litellm

                fn = litellm.completion
            fn(**kwargs)
            latency_ms = int(round((time.perf_counter() - started) * 1000))
            return {
                "ok": True,
                "model": chosen_model,
                "latency_ms": latency_ms,
                "message": "connection ok",
            }
        except Exception as exc:  # noqa: BLE001 - connection errors are reported as data
            latency_ms = int(round((time.perf_counter() - started) * 1000))
            message = redact_text(str(exc), [api_key] if api_key else [])[:300]
            return {
                "ok": False,
                "model": chosen_model,
                "latency_ms": latency_ms,
                "message": message or "connection failed",
            }

    # ------------------------------------------------------------------ settings
    def roles(self) -> dict[str, dict[str, str | None]]:
        with self._lock:
            return {
                role: dict(assignment)
                for role, assignment in self._load()["roles"].items()
            }

    def update_roles(self, roles: dict[str, Any]) -> dict[str, dict[str, str | None]]:
        if not isinstance(roles, dict):
            raise SettingsError("roles must be an object")
        with self._lock:
            settings = self._load()
            for role, assignment in roles.items():
                if role not in ROLES:
                    raise SettingsError(f"unknown role: {role}")
                if assignment is None:
                    settings["roles"][role] = {"provider_id": None, "model": None}
                    continue
                if not isinstance(assignment, dict):
                    raise SettingsError(f"role {role} must be an object")
                provider_id = assignment.get("provider_id")
                model = assignment.get("model")
                if provider_id in (None, ""):
                    settings["roles"][role] = {"provider_id": None, "model": None}
                    continue
                provider = next(
                    (
                        item
                        for item in settings["providers"]
                        if item.get("id") == provider_id
                    ),
                    None,
                )
                if provider is None:
                    raise SettingsError(f"unknown provider: {provider_id}")
                chosen = str(model).strip() if model not in (None, "") else ""
                if not chosen:
                    chosen = str(provider.get("default_model") or "")
                settings["roles"][role] = {
                    "provider_id": provider_id,
                    "model": chosen or None,
                }
            self._save(settings)
            return {role: dict(item) for role, item in settings["roles"].items()}

    def font_scale(self) -> float:
        with self._lock:
            return float(self._load()["font_scale"])

    def set_font_scale(self, value: float) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SettingsError("font_scale must be a number between 0.9 and 1.25")
        if value < 0.9 or value > 1.25:
            raise SettingsError("font_scale must be between 0.9 and 1.25")
        with self._lock:
            settings = self._load()
            settings["font_scale"] = round(float(value), 3)
            self._save(settings)

    def approval_default(self) -> bool:
        with self._lock:
            return bool(self._load()["approval_default"])

    def set_approval_default(self, value: bool) -> None:
        if not isinstance(value, bool):
            raise SettingsError("approval_default must be a boolean")
        with self._lock:
            settings = self._load()
            settings["approval_default"] = value
            self._save(settings)

    def budgets_overrides(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._load()["budgets"])

    def set_budgets(self, budgets: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(budgets, dict):
            raise SettingsError("budgets must be an object")
        with self._lock:
            settings = self._load()
            merged = dict(settings["budgets"])
            for key, value in budgets.items():
                if key not in BUDGET_FIELDS:
                    raise SettingsError(f"unknown budget field: {key}")
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise SettingsError(f"budget {key} must be a number")
                if value <= 0:
                    raise SettingsError(f"budget {key} must be greater than 0")
                if key in _INT_BUDGET_FIELDS:
                    if float(value) != int(value):
                        raise SettingsError(f"budget {key} must be an integer")
                    merged[key] = int(value)
                else:
                    merged[key] = float(value)
            settings["budgets"] = merged
            self._save(settings)
            return dict(merged)

    def default_mode_override(self) -> str | None:
        with self._lock:
            value = self._load()["default_mode"]
            return value if value in {"mock", "live"} else None

    def set_default_mode(self, value: str | None) -> None:
        if value is not None and value not in {"mock", "live"}:
            raise SettingsError("default_mode must be 'mock' or 'live'")
        with self._lock:
            settings = self._load()
            settings["default_mode"] = value
            self._save(settings)

    # ------------------------------------------------------------------ builtin tools
    def disabled_builtin_tools(self) -> list[str]:
        with self._lock:
            return list(self._load()["disabled_builtin_tools"])

    def set_disabled_builtin_tools(self, names: list[str]) -> list[str]:
        if not isinstance(names, list):
            raise SettingsError("disabled_builtin_tools must be a list of tool names")
        cleaned: set[str] = set()
        for item in names:
            if not isinstance(item, str):
                raise SettingsError("disabled_builtin_tools items must be strings")
            name = item.strip()
            if name not in BUILTIN_TOOL_NAMES:
                raise SettingsError(f"unknown builtin tool: {name}")
            cleaned.add(name)
        ordered = [name for name in BUILTIN_TOOL_NAMES if name in cleaned]
        with self._lock:
            settings = self._load()
            settings["disabled_builtin_tools"] = ordered
            self._save(settings)
        return ordered

    def set_builtin_tool_enabled(self, name: str, enabled: bool) -> list[str]:
        if name not in BUILTIN_TOOL_NAMES:
            raise KeyError(name)
        if not isinstance(enabled, bool):
            raise SettingsError("enabled must be a boolean")
        with self._lock:
            current = list(self._load()["disabled_builtin_tools"])
            if enabled:
                current = [item for item in current if item != name]
            elif name not in current:
                current.append(name)
            return self.set_disabled_builtin_tools(current)

    # ------------------------------------------------------------------ LLM resolution
    def secret_values(self) -> list[str]:
        with self._lock:
            secrets = self._load_secrets()
        values = [value for value in secrets.values() if len(value) >= 4]
        values.extend(secret_values_from_env())
        return list(dict.fromkeys(values))

    def llm_config(self) -> LLMConfig:
        base = LLMConfig.from_env()
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
        overrides: dict[str, RoleLLMConfig] = {}
        for role in ROLES:
            assignment = settings["roles"].get(role) or {}
            provider_id = assignment.get("provider_id")
            if not provider_id:
                continue
            provider = next(
                (
                    item
                    for item in settings["providers"]
                    if item.get("id") == provider_id
                ),
                None,
            )
            if provider is None:
                continue
            model = str(assignment.get("model") or provider.get("default_model") or "").strip()
            if not model:
                continue
            key = secrets.get(provider_id, "")
            overrides[role] = RoleLLMConfig(
                model=model,
                base_url=provider.get("base_url") or None,
                api_key=SecretStr(key) if key else None,
                api_style=provider.get("api_style", "openai"),
            )
        return base.model_copy(update={"role_configs": overrides})

    def resolved_models(self) -> dict[str, str | None]:
        config = self.llm_config()
        models: dict[str, str | None] = {}
        for role in ROLES:
            try:
                models[role] = config.model_for(role)  # type: ignore[arg-type]
            except LLMConfigurationError:
                models[role] = None
        return models

    def live_configured(self) -> bool:
        config = self.llm_config()
        for role in ROLES:
            try:
                config.model_for(role)  # type: ignore[arg-type]
                config.api_key_for(role)  # type: ignore[arg-type]
            except LLMConfigurationError:
                return False
        return True

    def api_key_configured(self) -> bool:
        config = self.llm_config()
        try:
            config.api_key_value()
            return True
        except LLMConfigurationError:
            pass
        with self._lock:
            secrets = self._load_secrets()
        return any(bool(value) for value in secrets.values())

    def public(self) -> dict[str, Any]:
        with self._lock:
            settings = self._load()
            secrets = self._load_secrets()
        return {
            "providers": [
                self._public_provider(provider, secrets)
                for provider in settings["providers"]
            ],
            "roles": {
                role: dict(settings["roles"].get(role) or {"provider_id": None, "model": None})
                for role in ROLES
            },
            "font_scale": float(settings["font_scale"]),
            "approval_default": bool(settings["approval_default"]),
            "disabled_builtin_tools": list(settings["disabled_builtin_tools"]),
        }
