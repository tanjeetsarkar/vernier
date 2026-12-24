"""Task handler registry for the background worker (M2 adds pipeline/parse/watch tasks)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from omni_bi.worker.queue import Job

TaskHandler = Callable[[Job], Awaitable[dict[str, Any] | None]]


class TaskRegistry:
    """Maps durable job `task_type` names to async worker handlers."""

    def __init__(self) -> None:
        self._handlers: dict[str, TaskHandler] = {}

    def register(self, task_type: str, handler: TaskHandler) -> None:
        self._handlers[task_type] = handler

    def get(self, task_type: str) -> TaskHandler | None:
        return self._handlers.get(task_type)

    def names(self) -> list[str]:
        return sorted(self._handlers)


async def _noop_task(job: Job) -> dict[str, Any]:
    return {"ok": True, "task_type": job.task_type, "echo": job.payload}


def build_default_tasks() -> TaskRegistry:
    """Return the baseline M1 task registry (does not open DuckDB or external clients)."""
    registry = TaskRegistry()
    registry.register("noop", _noop_task)
    return registry
