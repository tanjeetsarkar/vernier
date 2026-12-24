"""Workspace status, policy (incl. the public-web opt-in), auto-digests, and starter chips."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import SourceDigest, StarterState, WorkspaceSettings, WorkspaceStatus
from omni_bi.security.rbac import require_role
from omni_bi.starters import starter_state

router = APIRouter(tags=["workspace"])


@router.get("/workspace", response_model=WorkspaceStatus)
async def get_workspace(services: ServicesDep) -> WorkspaceStatus:
    return await services.workspace_status()


@router.put(
    "/workspace/settings",
    response_model=WorkspaceStatus,
    dependencies=[Depends(require_role("admin"))],
)
async def update_settings(body: WorkspaceSettings, services: ServicesDep) -> WorkspaceStatus:
    """Toggle workspace policy. Web search takes effect only if a provider is also configured."""
    await services.store.set_workspace_settings(body)
    return await services.workspace_status()


@router.get("/workspace/starter-state", response_model=StarterState)
async def get_starter_state(services: ServicesDep, project: ProjectDep) -> StarterState:
    """Recent source digests and starter questions for an empty thread."""
    return await starter_state(services.store, project_id=project.id)


@router.get("/sources/{source_id}/digest", response_model=SourceDigest)
async def get_source_digest(
    source_id: str, services: ServicesDep, project: ProjectDep
) -> SourceDigest:
    digest = await services.store.get_digest(source_id, project_id=project.id)
    if digest is None:
        raise HTTPException(404, "no digest for this source")
    return digest
