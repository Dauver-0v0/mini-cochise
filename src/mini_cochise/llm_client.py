"""LiteLLM wrapper with usage accounting, secret redaction and offline mock mode (S4)."""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr

from .models import REASONING_EFFORTS, StrictModel

LLMRole = Literal["planner", "executor", "compressor"]

_ROLE_ENV = {
    "planner": ("planner_model", "PLANNER_MODEL"),
    "executor": ("executor_model", "EXECUTOR_MODEL"),
    "compressor": ("compressor_model", "COMPRESSOR_MODEL"),
}


def _sanitize_no_proxy() -> None:
    """Drop malformed bracketed IPv6 tokens from NO_PROXY.

    Some host shells expose values like ``deepseek.com,localhost,[::1]``;
    httpx/OpenAI clients then fail with ``Invalid port: ':1]'`` before the
    request reaches the model provider.
    """

    for name in ("NO_PROXY", "no_proxy"):
        raw = os.environ.get(name)
        if not raw:
            continue
        parts = [
            part.strip()
            for part in raw.split(",")
            if part.strip() and "[" not in part and "]" not in part
        ]
        cleaned = ",".join(parts)
        if cleaned != raw:
            os.environ[name] = cleaned


class LLMError(RuntimeError):
    """Base error for LLM configuration and client failures."""


class LLMConfigurationError(LLMError):
    """Raised when a live LLM call lacks a required model or API key."""


class LLMClientError(LLMError):
    """Raised when a provider call fails."""


class LLMUsage(StrictModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cost: float = Field(default=0.0, ge=0)
    duration_ms: int = Field(default=0, ge=0)


class LLMResponse(StrictModel):
    text: str
    model: str
    mock: bool = False
    usage: LLMUsage = Field(default_factory=LLMUsage)


class LLMCallRecord(StrictModel):
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    role: str
    model: str
    mock: bool
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0
    duration_ms: int = 0


class RoleLLMConfig(StrictModel):
    """Per-role provider override (model, base_url, key, API style)."""

    model: str = Field(min_length=1)
    base_url: str | None = None
    api_key: SecretStr | None = None
    api_style: Literal["openai", "litellm"] = "openai"


class LLMConfig(StrictModel):
    planner_model: str | None = None
    executor_model: str | None = None
    compressor_model: str | None = None
    api_key: SecretStr | None = None
    base_url: str | None = None
    role_configs: dict[str, RoleLLMConfig] = Field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "LLMConfig":
        source = os.environ if env is None else env

        def _get(name: str) -> str | None:
            value = source.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
            return None

        raw_key = _get("LITELLM_API_KEY")
        return cls(
            planner_model=_get("PLANNER_MODEL"),
            executor_model=_get("EXECUTOR_MODEL"),
            compressor_model=_get("COMPRESSOR_MODEL"),
            api_key=SecretStr(raw_key) if raw_key else None,
            base_url=_get("LITELLM_BASE_URL"),
        )

    def role_config(self, role: LLMRole) -> RoleLLMConfig | None:
        return self.role_configs.get(role)

    def model_for(self, role: LLMRole) -> str:
        override = self.role_config(role)
        if override is not None and override.model:
            return override.model
        field_name, env_name = _ROLE_ENV[role]
        model = getattr(self, field_name)
        if not model:
            raise LLMConfigurationError(
                f"{env_name} is not set; configure it in the environment or .env"
            )
        return model

    def api_key_value(self) -> str:
        key = self.api_key.get_secret_value().strip() if self.api_key else ""
        if not key or key == "your-key":
            raise LLMConfigurationError(
                "LITELLM_API_KEY is not set; configure it in the environment or .env"
            )
        return key

    def api_key_for(self, role: LLMRole) -> str:
        override = self.role_config(role)
        if override is not None and override.api_key is not None:
            key = override.api_key.get_secret_value().strip()
            if key and key != "your-key":
                return key
        return self.api_key_value()

    def base_url_for(self, role: LLMRole) -> str | None:
        override = self.role_config(role)
        if override is not None and override.base_url:
            return override.base_url
        return self.base_url

    def api_style_for(self, role: LLMRole) -> Literal["openai", "litellm"]:
        override = self.role_config(role)
        if override is not None:
            return override.api_style
        return "litellm"


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_text(raw: Any) -> str:
    choices = _field(raw, "choices") or []
    if not choices:
        return ""
    first = choices[0]
    message = _field(first, "message")
    content = _field(message, "content") if message is not None else _field(first, "text")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif hasattr(item, "text"):
                parts.append(str(item.text))
        return "".join(parts)
    return "" if content is None else str(content)


def _token_count(value: Any) -> int:
    """Coerce provider-reported token counts defensively (non-negative ints)."""

    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _extract_usage(raw: Any) -> LLMUsage:
    usage = _field(raw, "usage") or {}
    prompt_tokens = _token_count(_field(usage, "prompt_tokens", 0))
    completion_tokens = _token_count(_field(usage, "completion_tokens", 0))
    reported_total = _token_count(
        _field(usage, "total_tokens", prompt_tokens + completion_tokens)
    )
    total_tokens = reported_total or (prompt_tokens + completion_tokens)
    hidden = _field(raw, "_hidden_params") or {}
    cost_value = _field(hidden, "response_cost")
    if cost_value is None:
        try:
            import litellm

            cost_value = litellm.completion_cost(completion_response=raw)
        except Exception:
            cost_value = 0.0
    try:
        cost = max(0.0, float(cost_value or 0.0))
    except (TypeError, ValueError):
        cost = 0.0
    if not math.isfinite(cost):
        cost = 0.0
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost=cost,
    )


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[REDACTED]") if secret else text


def _is_reasoning_effort_rejection(exc: Exception) -> bool:
    """Whether a provider error looks like it rejected the reasoning_effort parameter."""

    text = str(exc).lower()
    return (
        "reasoning_effort" in text
        or "reasoning effort" in text
        or "reasoning-effort" in text
    )


class LLMClient:
    """Call LiteLLM by role, or return offline mock responses without network access."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        *,
        mock: bool = False,
        log_path: Path | str | None = None,
        mock_handler: Callable[[str, list[dict[str, str]]], str] | None = None,
        completion_fn: Callable[..., Any] | None = None,
        reasoning_effort: str = "auto",
    ) -> None:
        _sanitize_no_proxy()
        self.config = config or LLMConfig.from_env()
        self.mock = mock
        self.log_path = Path(log_path) if log_path is not None else None
        self.mock_handler = mock_handler
        self.completion_fn = completion_fn
        self.calls: list[LLMResponse] = []
        self._reasoning_effort = "auto"
        self.reasoning_effort = reasoning_effort

    @property
    def reasoning_effort(self) -> str:
        return self._reasoning_effort

    @reasoning_effort.setter
    def reasoning_effort(self, value: str | None) -> None:
        normalized = str(value or "auto").strip().lower()
        if normalized not in REASONING_EFFORTS:
            normalized = "auto"
        self._reasoning_effort = normalized

    @staticmethod
    def _normalize_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        for message in messages:
            if not isinstance(message, Mapping):
                raise ValueError("each message must be a mapping")
            role = message.get("role")
            content = message.get("content")
            if not isinstance(role, str) or not role or not isinstance(content, str):
                raise ValueError("each message needs string role and content")
            normalized.append({"role": role, "content": content})
        if not normalized:
            raise ValueError("messages must not be empty")
        return normalized

    def _default_mock_text(self, role: str) -> str:
        if role == "planner":
            return json.dumps(
                {
                    "goal": "Inspect the task workspace and recover the access proof.",
                    "hypothesis": "The task description indicates the proof can be recovered locally.",
                    "allowed_tools": ["read_file", "submit_proof"],
                    "max_executor_steps": 3,
                    "success_criteria": "The local verifier accepts the access proof.",
                },
                ensure_ascii=False,
            )
        return "{}"

    def _call_litellm(self, **call_kwargs: Any) -> Any:
        import litellm

        try:
            return litellm.completion(**call_kwargs)
        except Exception as exc:
            # Some providers reject response_format; fall back once to text parsing.
            if (
                "response_format" in call_kwargs
                and "response_format" in str(exc).lower()
            ):
                fallback = {
                    key: value
                    for key, value in call_kwargs.items()
                    if key != "response_format"
                }
                return litellm.completion(**fallback)
            raise

    def _invoke_provider(
        self, call_kwargs: dict[str, Any], *, api_key: str
    ) -> Any:
        """Invoke the provider, falling back once without reasoning_effort."""

        def _run(kwargs: dict[str, Any]) -> Any:
            if self.completion_fn is not None:
                return self.completion_fn(**kwargs)
            return self._call_litellm(**kwargs)

        try:
            return _run(call_kwargs)
        except LLMError:
            raise
        except Exception as exc:
            if "reasoning_effort" in call_kwargs and _is_reasoning_effort_rejection(exc):
                fallback = {
                    key: value
                    for key, value in call_kwargs.items()
                    if key != "reasoning_effort"
                }
                try:
                    return _run(fallback)
                except LLMError:
                    raise
                except Exception as fallback_exc:
                    message = _redact(str(fallback_exc), api_key)
                    raise LLMClientError(f"LLM call failed: {message}") from fallback_exc
            message = _redact(str(exc), api_key)
            raise LLMClientError(f"LLM call failed: {message}") from exc

    def complete(
        self,
        role: LLMRole,
        messages: Sequence[Mapping[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        mock_response: str | None = None,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        _sanitize_no_proxy()
        if role not in _ROLE_ENV:
            raise ValueError(f"unknown LLM role: {role!r}")
        normalized = self._normalize_messages(messages)
        started = time.perf_counter()
        if self.mock:
            if self.mock_handler is not None:
                text = str(self.mock_handler(role, normalized))
            elif mock_response is not None:
                text = str(mock_response)
            else:
                text = self._default_mock_text(role)
            response = LLMResponse(
                text=text,
                model=f"mock/{role}",
                mock=True,
                usage=LLMUsage(duration_ms=max(0, int(round((time.perf_counter() - started) * 1000)))),
            )
        else:
            model = self.config.model_for(role)
            api_key = self.config.api_key_for(role)
            base_url = self.config.base_url_for(role)
            call_model = model
            if (
                base_url
                and self.config.api_style_for(role) == "openai"
                and "/" not in model
            ):
                call_model = f"openai/{model}"
            call_kwargs: dict[str, Any] = {
                "model": call_model,
                "messages": normalized,
                "api_key": api_key,
                "temperature": temperature,
            }
            if base_url:
                call_kwargs["base_url"] = base_url
            if max_tokens is not None:
                call_kwargs["max_tokens"] = max_tokens
            if response_format is not None:
                call_kwargs["response_format"] = response_format
            effort = (
                reasoning_effort
                if reasoning_effort is not None
                else self.reasoning_effort
            )
            effort = str(effort or "auto").strip().lower()
            if effort not in REASONING_EFFORTS:
                effort = "auto"
            if effort != "auto":
                call_kwargs["reasoning_effort"] = effort
            raw = self._invoke_provider(call_kwargs, api_key=api_key)
            usage = _extract_usage(raw)
            usage.duration_ms = max(
                0, int(round((time.perf_counter() - started) * 1000))
            )
            response = LLMResponse(
                text=_extract_text(raw),
                model=model,
                mock=False,
                usage=usage,
            )

        self.calls.append(response)
        if self.log_path is not None:
            record = LLMCallRecord(
                role=role,
                model=response.model,
                mock=response.mock,
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
                cost=response.usage.cost,
                duration_ms=response.usage.duration_ms,
            )
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(record.model_dump_json() + "\n")
            except OSError:
                # Usage/log persistence is diagnostic; a broken log path must
                # not turn an already completed model call into a run failure.
                pass
        return response
