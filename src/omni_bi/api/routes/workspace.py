"""Workspace status and policy (`/v1/workspace`), including the public-web opt-in."""

from __future__ import annotations

from fastapi import APIRouter

from omni_bi.api.deps import ServicesDep
from omni_bi.models import WorkspaceSettings, WorkspaceStatus

router = APIRouter(tags=["workspace"])


@router.get("/workspace", response_model=WorkspaceStatus)
async def get_workspace(services: ServicesDep) -> WorkspaceStatus:
    return await services.workspace_status()


@router.put("/workspace/settings", response_model=WorkspaceStatus)
async def update_settings(body: WorkspaceSettings, services: ServicesDep) -> WorkspaceStatus:
    """Toggle workspace policy. Web search takes effect only if a provider is also configured."""
    await services.store.set_workspace_settings(body)
    return await services.workspace_status()
