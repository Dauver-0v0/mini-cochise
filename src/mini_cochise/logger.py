"""JSONL event logger for a single run (S5)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .models import Event, EventName


class EventLogger:
    def __init__(
        self,
        path: Path | str,
        run_id: str,
        task_id: str,
        *,
        on_event: Callable[[Event], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.task_id = task_id
        self.on_event = on_event
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[Event] = []
        self._counter = 0

    def emit(
        self,
        event: EventName,
        *,
        agent: str | None = None,
        model: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        cost: float | None = None,
        duration_ms: int | None = None,
        tool: str | None = None,
        args_summary: str | None = None,
        result_summary: str | None = None,
        before_tokens: int | None = None,
        after_tokens: int | None = None,
    ) -> Event:
        self._counter += 1
        entry = Event(
            id=f"E{self._counter}",
            run_id=self.run_id,
            task_id=self.task_id,
            event=event,
            agent=agent,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
            duration_ms=duration_ms,
            tool=tool,
            args_summary=args_summary,
            result_summary=result_summary,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
        )
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")
        self.events.append(entry)
        if self.on_event is not None:
            try:
                self.on_event(entry)
            except Exception:
                # A broken observer must never abort the agent run.
                pass
        return entry
