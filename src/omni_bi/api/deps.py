"""Shared FastAPI dependencies: service access and the optional local API key check."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Query, Request

from omni_bi.harness.runner import RunManager
from omni_bi.project_models import DEFAULT_PROJECT_ID, ProjectSummary
from omni_bi.services import Services


def get_services(request: Request) -> Services:
    return request.app.state.services


def get_runs(request: Request) -> RunManager:
    return request.app.state.runs


def require_api_key(
    request: Request,
    x_api_key: Annotated[str | None, Header()] = None,
    api_key: Annotated[str | None, Query(include_in_schema=False)] = None,
) -> None:
    """If `OMNI_API_KEY` is set, require it via `X-API-Key` (or `?api_key=` for EventSource)."""
    expected = request.app.state.services.settings.omni_api_key
    if not expected:
        return
    supplied = x_api_key or api_key or ""
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


ServicesDep = Annotated[Services, Depends(get_services)]
RunsDep = Annotated[RunManager, Depends(get_runs)]


async def get_project_scope(
    services: ServicesDep, project_id: str = DEFAULT_PROJECT_ID
) -> ProjectSummary:
    return await services.require_project(project_id)


ProjectDep = Annotated[ProjectSummary, Depends(get_project_scope)]
