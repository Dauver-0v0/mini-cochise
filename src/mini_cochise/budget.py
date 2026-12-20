"""Run budget tracking shared by Controller, Planner and Executor (S5)."""

from __future__ import annotations

import time
from collections.abc import Callable

from .llm_client import LLMUsage


class RunBudget:
    def __init__(
        self,
        *,
        max_planner_rounds: int,
        max_executor_steps: int,
        max_total_steps: int,
        max_run_tokens: int,
        max_run_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.clock = clock
        self.max_planner_rounds = max_planner_rounds
        self.max_executor_steps = max_executor_steps
        self.max_total_steps = max_total_steps
        self.max_run_tokens = max_run_tokens
        self.max_run_seconds = max_run_seconds
        self.started_at = clock()
        self.planner_rounds = 0
        self.steps_used = 0
        self.tool_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.cost = 0.0

    def elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.started_at)

    def remaining_steps(self) -> int:
        return max(0, self.max_total_steps - self.steps_used)

    def remaining_tokens(self) -> int:
        return max(0, self.max_run_tokens - self.total_tokens)

    def remaining_seconds(self) -> float:
        return max(0.0, self.max_run_seconds - self.elapsed_s())

    def record_planner_round(self) -> None:
        self.planner_rounds += 1

    def record_tool_step(self) -> None:
        self.steps_used += 1
        self.tool_calls += 1

    def add_usage(self, usage: LLMUsage | None) -> None:
        if usage is None:
            return
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.total_tokens += usage.total_tokens or (
            usage.prompt_tokens + usage.completion_tokens
        )
        self.cost += usage.cost

    def exhausted_reason(self) -> str | None:
        if self.steps_used >= self.max_total_steps:
            return "max_total_steps"
        if self.total_tokens >= self.max_run_tokens:
            return "max_run_tokens"
        if self.elapsed_s() >= self.max_run_seconds:
            return "max_run_seconds"
        return None
