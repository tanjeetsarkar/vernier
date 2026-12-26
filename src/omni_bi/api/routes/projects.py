"""Project lifecycle, session state snapshots, and shared source links."""

from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.api.deps import ServicesDep
from omni_bi.project_models import (
    LinkedProjectSource,
    ProjectCreate,
    ProjectPatch,
    ProjectSourceLink,
    ProjectStatus,
    ProjectSummary,
    StageMode,
)
from omni_bi.reports.models import LivingReport
from omni_bi.services import Services

router = APIRouter(tags=["projects"])


class ProjectSessionState(BaseModel):
    project_id: str
    active_thread_id: str | None = None
    stage_mode: StageMode = "report"
    report: LivingReport | None = None
    messages: list[dict[str, Any]] = Field(default_factory=list)
    ontology_node_count: int = 0


class ProjectSessionStatePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_thread_id: str | None = None
    stage_mode: StageMode | None = None


async def _build_project_state(services: Services, project_id: str) -> ProjectSessionState:
    active_thread_id, stage_mode = await services.store.get_project_state(project_id)
    report = await services.store.get_latest_report(project_id)
    messages: list[dict[str, Any]] = []
    if active_thread_id is not None:
        runs = await services.store.list_runs(active_thread_id)
        messages = [
            {
                "run_id": r.id,
                "thread_id": r.thread_id,
                "prompt": r.prompt,
                "status": r.status,
                "final_answer": r.final_answer,
                "error": r.error,
                "created_at": r.created_at.isoformat(),
                "updated_at": r.updated_at.isoformat(),
            }
            for r in runs
        ]
    ontology_node_count = len(await services.store.list_ontology_nodes(project_id))
    return ProjectSessionState(
        project_id=project_id,
        active_thread_id=active_thread_id,
        stage_mode=stage_mode,
        report=report,
        messages=messages,
        ontology_node_count=ontology_node_count,
    )


@router.get("/projects")
async def list_projects(
    services: ServicesDep, status: ProjectStatus | None = None
) -> list[ProjectSummary]:
    return await services.store.list_projects(status)


@router.post("/projects", status_code=201)
async def create_project(
    services: ServicesDep, body: ProjectCreate | None = None
) -> ProjectSummary:
    return await services.store.create_project(body.name if body else None)


@router.get("/projects/{project_id}")
async def get_project(project_id: str, services: ServicesDep) -> ProjectSummary:
    return await services.require_project(project_id)


@router.patch("/projects/{project_id}")
async def patch_project(
    project_id: str, body: ProjectPatch, services: ServicesDep
) -> ProjectSummary:
    return await services.store.patch_project(project_id, body)


@router.get("/projects/{project_id}/state", response_model=ProjectSessionState)
async def get_project_state(project_id: str, services: ServicesDep) -> ProjectSessionState:
    await services.require_project(project_id)
    return await _build_project_state(services, project_id)


@router.patch("/projects/{project_id}/state", response_model=ProjectSessionState)
async def patch_project_state(
    project_id: str, body: ProjectSessionStatePatch, services: ServicesDep
) -> ProjectSessionState:
    await services.require_project(project_id)
    update_active_thread = "active_thread_id" in body.model_fields_set
    try:
        await services.store.patch_project_state(
            project_id,
            active_thread_id=body.active_thread_id,
            update_active_thread=update_active_thread,
            stage_mode=body.stage_mode,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return await _build_project_state(services, project_id)


@router.post("/projects/{project_id}/sources", status_code=201)
async def link_source(
    project_id: str, body: ProjectSourceLink, services: ServicesDep
) -> LinkedProjectSource:
    kind = await services.store.link_project_source(project_id, body.source_id)
    return LinkedProjectSource(project_id=project_id, source_id=body.source_id, source_kind=kind)


@router.delete("/projects/{project_id}/sources/{source_id}", status_code=204)
async def unlink_source(project_id: str, source_id: str, services: ServicesDep) -> Response:
    if not await services.store.unlink_project_source(project_id, source_id):
        raise HTTPException(404, "source is not linked to this project")
    return Response(status_code=204)
