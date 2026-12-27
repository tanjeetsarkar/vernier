"""Typed run-event bus, SSE serialization, and the step recorder behind the live activity timeline.

Every event is persisted to the `run_events` table *before* it is published to live
subscribers, so a reconnecting client can replay from `Last-Event-ID` without gaps. Step
events wrap each unit of work (routing, probes, LLM calls, tools, actions) so the UI can show
what is happening now, how long it took, and what came out — using only public payloads.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from omni_bi.models import (
    ActivityDetail,
    EventType,
    RunEvent,
    StepCompletedPayload,
    StepKind,
    StepStartedPayload,
    StepStatus,
    new_id,
)
from omni_bi.redact import redact_text
from omni_bi.store.base import MetadataStore


class RunEventBus(Protocol):
    """Protocol implemented by in-memory `EventBus` and distributed `RedisEventBus`."""

    store: MetadataStore

    async def publish(
        self, run_id: str, event_type: EventType, payload: BaseModel | dict[str, Any]
    ) -> RunEvent: ...

    def subscribe(self, run_id: str) -> Any: ...


class EventBus:
    """Persist-then-publish fan-out of run events to in-process SSE subscribers."""

    def __init__(self, store: MetadataStore) -> None:
        self.store = store
        self._subscribers: dict[str, set[asyncio.Queue[RunEvent]]] = defaultdict(set)

    async def publish(
        self, run_id: str, event_type: EventType, payload: BaseModel | dict[str, Any]
    ) -> RunEvent:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        event = await self.store.append_event(run_id, event_type, data)
        for queue in list(self._subscribers.get(run_id, ())):
            queue.put_nowait(event)
        return event

    @asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue[RunEvent]]:
        queue: asyncio.Queue[RunEvent] = asyncio.Queue()
        self._subscribers[run_id].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[run_id].discard(queue)
            if not self._subscribers[run_id]:
                self._subscribers.pop(run_id, None)


def sse_format(event: RunEvent) -> str:
    """Encode one event as an SSE frame; `id` is the per-run seq used for `Last-Event-ID`."""
    body = json.dumps(event.model_dump(mode="json"), separators=(",", ":"))
    return f"id: {event.seq}\nevent: {event.event_type}\ndata: {body}\n\n"


SSE_PING = ": ping\n\n"

FacetEventStatus = Literal["pending", "covered_locally", "completed", "skipped", "blocked", "failed"]


class ResearchPlanFacetPayload(BaseModel):
    facet_id: str
    label: str
    search_query: str
    status: FacetEventStatus


class ResearchPlanReadyPayload(BaseModel):
    pack_id: str
    subject: str
    facets: list[ResearchPlanFacetPayload]


class FacetCompletedPayload(BaseModel):
    facet_id: str
    sources_added: int
    status: Literal["completed", "skipped", "blocked", "failed"]


@dataclass
class Step:
    """Mutable outcome of a running step; filled in by the code inside `StepRecorder.step`."""

    id: str
    kind: StepKind
    label: str
    status: StepStatus = "ok"
    summary: str = ""
    details: list[ActivityDetail] = field(default_factory=list[ActivityDetail])


class StepRecorder:
    """Emits `step_started`/`step_completed` around a block, with timing and redacted text."""

    def __init__(self, bus: RunEventBus, run_id: str) -> None:
        self.bus = bus
        self.run_id = run_id

    @asynccontextmanager
    async def step(self, kind: StepKind, label: str) -> AsyncIterator[Step]:
        step = Step(id=new_id("stp"), kind=kind, label=label)
        await self.bus.publish(
            self.run_id, "step_started", StepStartedPayload(step_id=step.id, kind=kind, label=label)
        )
        started = time.monotonic()
        try:
            yield step
        except asyncio.CancelledError:
            step.status, step.summary = "cancelled", step.summary or "Cancelled"
            await asyncio.shield(self._complete(step, started))
            raise
        except Exception as exc:
            step.status = "error"
            step.summary = step.summary or redact_text(f"{type(exc).__name__}: {exc}", 300)
            await self._complete(step, started)
            raise
        await self._complete(step, started)

    async def _complete(self, step: Step, started: float) -> None:
        payload = StepCompletedPayload(
            step_id=step.id,
            status=step.status,
            summary=redact_text(step.summary or step.label, 400),
            details=[
                ActivityDetail(label=d.label[:80], value=redact_text(d.value, 600))
                for d in step.details
            ],
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        await self.bus.publish(self.run_id, "step_completed", payload)
