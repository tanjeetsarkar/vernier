"""Project lifecycle and shared source links."""

from fastapi import APIRouter, HTTPException, Response

from omni_bi.api.deps import ServicesDep
from omni_bi.project_models import (
    LinkedProjectSource,
    ProjectCreate,
    ProjectPatch,
    ProjectSourceLink,
    ProjectStatus,
    ProjectSummary,
)

router = APIRouter(tags=["projects"])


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
