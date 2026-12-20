"""JSONL event logger for a single run (S5, thread-safe for 0.5.0)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from .models import Event, EventName
from .storage import redact_text


class EventLogger:
    def __init__(
        self,
        path: Path | str,
        run_id: str,
        task_id: str,
        *,
        on_event: Callable[[Event], None] | None = None,
        start_counter: int = 0,
        initial_events: list[Event] | None = None,
    ) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.task_id = task_id
        self.on_event = on_event
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[Event] = list(initial_events or [])
        self._counter = start_counter
        self._lock = threading.RLock()

    @property
    def counter(self) -> int:
        with self._lock:
            return self._counter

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
        if isinstance(args_summary, str):
            args_summary = redact_text(args_summary)
        if isinstance(result_summary, str):
            result_summary = redact_text(result_summary)
        with self._lock:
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
