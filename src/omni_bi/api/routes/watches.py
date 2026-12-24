"""Recurring watches (`/v1/watches`): re-run endorsed SQL queries on schedule or data refresh."""

from __future__ import annotations

from datetime import UTC, datetime

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import new_id, utcnow
from omni_bi.security.rbac import require_role
from omni_bi.watch_models import Watch, WatchCreate, WatchPatch, WatchRunEnqueueResponse

router = APIRouter(tags=["watches"])


def next_cron_time(cron_expr: str, base: datetime | None = None) -> datetime:
    ref = (base or utcnow()).astimezone(UTC)
    return croniter(cron_expr, ref).get_next(datetime).astimezone(UTC)


@router.get("/watches", response_model=list[Watch])
async def list_watches(
    services: ServicesDep,
    project: ProjectDep,
    source_id: str | None = None,
    decision_id: str | None = None,
) -> list[Watch]:
    return await services.store.list_watches(
        project_id=project.id, source_id=source_id, decision_id=decision_id
    )


@router.post(
    "/watches",
    response_model=Watch,
    status_code=201,
    dependencies=[Depends(require_role("analyst"))],
)
async def create_watch(body: WatchCreate, services: ServicesDep, project: ProjectDep) -> Watch:
    await services.require_project(project.id, active=True)
    entry = await services.store.get_semantic_entry(body.semantic_entry_id)
    if entry is None or entry.project_id != project.id:
        raise HTTPException(404, "semantic entry not found in project")
    if not entry.sql_expression or not entry.sql_expression.strip():
        raise HTTPException(400, "watch requires a semantic entry with sql_expression")
    if body.decision_id is not None:
        dec = await services.store.get_decision(body.decision_id)
        if dec is None or dec.project_id != project.id:
            raise HTTPException(404, "decision not found in project")
    now = utcnow()
    watch = Watch(
        watch_id=new_id("wtc"),
        project_id=project.id,
        name=body.name.strip(),
        semantic_entry_id=entry.id,
        decision_id=body.decision_id,
        source_id=body.source_id,
        cron_expr=body.cron_expr,
        enabled=body.enabled,
        next_run_at=next_cron_time(body.cron_expr, now) if body.enabled else None,
        created_at=now,
        updated_at=now,
    )
    return await services.store.create_watch(watch)


@router.patch(
    "/watches/{watch_id}",
    response_model=Watch,
    dependencies=[Depends(require_role("analyst"))],
)
async def update_watch(
    watch_id: str, body: WatchPatch, services: ServicesDep, project: ProjectDep
) -> Watch:
    existing = await services.store.get_watch(watch_id)
    if existing is None or existing.project_id != project.id:
        raise HTTPException(404, "watch not found")
    updates = body.model_dump(exclude_unset=True)
    cron_expr = updates.get("cron_expr", existing.cron_expr)
    enabled = updates.get("enabled", existing.enabled)
    updates["updated_at"] = utcnow()
    if "cron_expr" in updates or "enabled" in updates:
        updates["next_run_at"] = next_cron_time(cron_expr) if enabled else None
    updated = await services.store.update_watch(watch_id, **updates)
    if updated is None:
        raise HTTPException(404, "watch not found")
    return updated


@router.delete(
    "/watches/{watch_id}",
    status_code=204,
    dependencies=[Depends(require_role("analyst"))],
)
async def delete_watch(watch_id: str, services: ServicesDep, project: ProjectDep) -> None:
    existing = await services.store.get_watch(watch_id)
    if existing is None or existing.project_id != project.id:
        raise HTTPException(404, "watch not found")
    await services.store.delete_watch(watch_id)


@router.post(
    "/watches/{watch_id}/run",
    response_model=WatchRunEnqueueResponse,
    status_code=202,
    dependencies=[Depends(require_role("analyst"))],
)
async def run_watch_now(
    watch_id: str, services: ServicesDep, project: ProjectDep
) -> WatchRunEnqueueResponse:
    watch = await services.store.get_watch(watch_id)
    if watch is None or watch.project_id != project.id:
        raise HTTPException(404, "watch not found")
    job = await services.job_queue.enqueue(
        "watch_eval",
        {"watch_id": watch.watch_id, "project_id": project.id},
        idempotency_key=f"watch_eval:{watch.watch_id}:manual:{new_id('req')}",
    )
    return WatchRunEnqueueResponse(watch_id=watch.watch_id, job_id=job.id, status="queued")
