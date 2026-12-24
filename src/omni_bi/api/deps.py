"""Shared FastAPI dependencies: service access, auth principal check, and project scoping."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from omni_bi.harness.runner import RunManager
from omni_bi.project_models import DEFAULT_PROJECT_ID, ProjectSummary
from omni_bi.security.auth import AuthPrincipal, get_current_principal
from omni_bi.services import Services


def get_services(request: Request) -> Services:
    return request.app.state.services


def get_runs(request: Request) -> RunManager:
    return request.app.state.runs


def require_api_key(request: Request) -> AuthPrincipal:
    """Enforce configured auth mode (`local` + optional `OMNI_API_KEY`, `forward_auth`, `oidc`)."""
    return get_current_principal(request)


ServicesDep = Annotated[Services, Depends(get_services)]
RunsDep = Annotated[RunManager, Depends(get_runs)]
PrincipalDep = Annotated[AuthPrincipal, Depends(require_api_key)]


async def get_project_scope(
    services: ServicesDep, project_id: str = DEFAULT_PROJECT_ID
) -> ProjectSummary:
    return await services.require_project(project_id)


ProjectDep = Annotated[ProjectSummary, Depends(get_project_scope)]
