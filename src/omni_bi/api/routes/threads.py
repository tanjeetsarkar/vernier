"""Threads (`/v1/threads`) and starting runs on them (`POST /v1/threads/{id}/runs`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.harness.runner import NotFoundError
from omni_bi.models import CreateRunRequest, CreateThreadRequest, Run, Thread
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.rbac import require_role
from omni_bi.telemetry_usage import ProjectBudgetExceededError, check_project_budget

router = APIRouter(tags=["threads"])


@router.post("/threads", response_model=Thread, status_code=201, dependencies=[Depends(require_role("analyst"))])
async def create_thread(body: CreateThreadRequest, services: ServicesDep) -> Thread:
    return await services.store.create_thread(body.title, project_id=body.project_id)


@router.get("/threads", response_model=list[Thread])
async def list_threads(services: ServicesDep, project: ProjectDep) -> list[Thread]:
    return await services.store.list_threads(project_id=project.id)


@router.get("/threads/{thread_id}", response_model=Thread)
async def get_thread(thread_id: str, services: ServicesDep, project: ProjectDep) -> Thread:
    thread = await services.store.get_thread(thread_id)
    if thread is None or thread.project_id != project.id:
        raise HTTPException(404, "thread not found")
    return thread


@router.post(
    "/threads/{thread_id}/runs",
    response_model=Run,
    status_code=202,
)
async def start_run(
    thread_id: str,
    body: CreateRunRequest,
    runs: RunsDep,
    services: ServicesDep,
    project: ProjectDep,
    principal: Annotated[AuthPrincipal, Depends(require_role("analyst"))],
) -> Run:
    """Start a run; follow progress at `GET /v1/runs/{run_id}/stream`."""
    budget = await check_project_budget(services.store, services.settings, project.id)
    if budget.exceeded:
        raise HTTPException(429, str(ProjectBudgetExceededError(budget)))
    try:
        return await runs.start(
            thread_id,
            body.prompt,
            project_id=project.id,
            user_id=principal.subject,
            user_role=principal.role,
        )
    except NotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/threads/{thread_id}/runs", response_model=list[Run])
async def list_runs(thread_id: str, services: ServicesDep, project: ProjectDep) -> list[Run]:
    await get_thread(thread_id, services, project)
    return await services.store.list_runs(thread_id)
