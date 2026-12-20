"""Run configuration loaded from configs/*.yaml (S5)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import Field, ValidationError

from .models import StrictModel


class RunConfigError(RuntimeError):
    """Raised when a run config file is missing or invalid."""


class RunConfig(StrictModel):
    max_planner_rounds: int = Field(default=6, ge=1)
    max_executor_steps: int = Field(default=8, ge=1)
    max_total_steps: int = Field(default=25, ge=1)
    max_run_tokens: int = Field(default=120000, ge=1)
    max_run_seconds: float = Field(default=900.0, gt=0)
    compression_token_threshold: int = Field(default=100, ge=1)
    compression_interval_rounds: int = Field(default=6, ge=1)

    @classmethod
    def from_yaml(cls, path: Path | str) -> "RunConfig":
        config_path = Path(path)
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise RunConfigError(f"config is not readable YAML: {config_path}") from exc
        if not isinstance(raw, dict):
            raise RunConfigError(f"config must be a mapping: {config_path}")
        try:
            return cls.model_validate(raw)
        except ValidationError as exc:
            raise RunConfigError(f"invalid config {config_path}: {exc}") from exc

    def with_max_steps(self, max_steps: int | None) -> "RunConfig":
        if max_steps is None:
            return self
        if max_steps < 1:
            raise RunConfigError("--max-steps must be >= 1")
        return self.model_copy(
            update={
                "max_total_steps": max_steps,
                "max_executor_steps": min(self.max_executor_steps, max_steps),
            }
        )
