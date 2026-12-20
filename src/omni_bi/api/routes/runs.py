"""Run inspection, SSE streaming with gapless `Last-Event-ID` replay, and cancellation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.harness.events import SSE_PING, sse_format
from omni_bi.harness.runner import ConflictError, NotFoundError, RunManager
from omni_bi.models import STREAM_CLOSING_EVENTS, ApprovalRequest, Run, RunEvent, ViewSpec

router = APIRouter(tags=["runs"])
PING_SECONDS = 15.0
ACTIVE = {"queued", "running"}


async def _run_or_404(services: ServicesDep, run_id: str, project_id: str) -> Run:
    run = await services.store.get_run(run_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(404, "run not found")
    return run


@router.get("/runs/{run_id}", response_model=Run)
async def get_run(run_id: str, services: ServicesDep, project: ProjectDep) -> Run:
    return await _run_or_404(services, run_id, project.id)


@router.get("/runs/{run_id}/events", response_model=list[RunEvent])
async def list_events(
    run_id: str, services: ServicesDep, project: ProjectDep, after: Annotated[int, Query(ge=0)] = 0
) -> list[RunEvent]:
    """Persisted event log (the same events the stream delivers), for audit and replay."""
    await _run_or_404(services, run_id, project.id)
    return await services.store.list_events(run_id, after_seq=after)


async def event_stream(
    runs: RunManager, run_id: str, after: int, request: Request
) -> AsyncIterator[str]:
    store = runs.store
    async with runs.bus.subscribe(run_id) as queue:
        sent = after
        for event in await store.list_events(run_id, after_seq=sent):
            yield sse_format(event)
            sent = event.seq
            if event.event_type in STREAM_CLOSING_EVENTS:
                return
        while True:
            run = await store.get_run(run_id)
            if queue.empty() and (
                run is None or (run.status not in ACTIVE and not runs.is_running(run_id))
            ):
                return
            try:
                event = await asyncio.wait_for(queue.get(), timeout=PING_SECONDS)
            except TimeoutError:
                if await request.is_disconnected():
                    return
                yield SSE_PING
                continue
            if event.seq <= sent:
                continue
            yield sse_format(event)
            sent = event.seq
            if event.event_type in STREAM_CLOSING_EVENTS:
                return


@router.get("/runs/{run_id}/stream", response_class=StreamingResponse)
async def stream(
    run_id: str,
    request: Request,
    services: ServicesDep,
    runs: RunsDep,
    project: ProjectDep,
    last_event_id: Annotated[str | None, Header()] = None,
    after: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    """SSE stream of `RunEvent`s. Resume with `Last-Event-ID: <seq>` (or `?after=<seq>`)."""
    await _run_or_404(services, run_id, project.id)
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    return StreamingResponse(
        event_stream(runs, run_id, start, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/cancel", response_model=Run)
async def cancel_run(run_id: str, runs: RunsDep, services: ServicesDep, project: ProjectDep) -> Run:
    await _run_or_404(services, run_id, project.id)
    try:
        return await runs.cancel(run_id)
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runs/{run_id}/views", response_model=list[ViewSpec])
async def run_views(run_id: str, services: ServicesDep, project: ProjectDep) -> list[ViewSpec]:
    await _run_or_404(services, run_id, project.id)
    return await services.store.list_views(run_id)


@router.get("/runs/{run_id}/approvals", response_model=list[ApprovalRequest])
async def run_approvals(
    run_id: str, services: ServicesDep, project: ProjectDep
) -> list[ApprovalRequest]:
    await _run_or_404(services, run_id, project.id)
    return await services.store.list_approvals(run_id=run_id)
