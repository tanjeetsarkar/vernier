"""Semantic layer (`/v1/semantic`) CRUD and 1-click run endorsement (`/v1/runs/{id}/endorse`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from omni_bi.api.deps import ProjectDep, RunsDep, ServicesDep
from omni_bi.api.routes.runs import _run_or_404
from omni_bi.learning_models import Playbook
from omni_bi.models import (
    EndorseRunRequest,
    SemanticEntry,
    SemanticEntryCreate,
    SemanticEntryPatch,
    SemanticKind,
)
from omni_bi.project_models import DEFAULT_PROJECT_ID, GLOBAL_PROJECT_ID
from omni_bi.security.rbac import require_role
from omni_bi.semantic import EndorseError, create_entry, endorse_run, patch_entry
from omni_bi.services import Services
from omni_bi.store.base import DuplicateNameError

router = APIRouter(tags=["semantic"])


async def _validate_scope(services: Services, project_id: str, *, active: bool = False) -> None:
    if project_id != GLOBAL_PROJECT_ID:
        await services.require_project(project_id, active=active)


def _validate_global(
    project_id: str, kind: SemanticKind, dataset_name: str | None, sql_expression: str | None
) -> None:
    if project_id == GLOBAL_PROJECT_ID and (
        kind != "glossary" or dataset_name is not None or sql_expression is not None
    ):
        raise HTTPException(
            422, "global entries must be glossary definitions without dataset or SQL"
        )


async def _entry_or_404(services: Services, entry_id: str, project_id: str) -> SemanticEntry:
    entry = await services.store.get_semantic_entry(entry_id)
    if entry is None or entry.project_id != project_id:
        raise HTTPException(404, "semantic entry not found")
    return entry


@router.get("/semantic", response_model=list[SemanticEntry])
async def list_entries(
    services: ServicesDep,
    kind: SemanticKind | None = None,
    dataset_name: str | None = None,
    endorsed: Annotated[bool | None, Query(description="true: endorsed only")] = None,
    project_id: str = DEFAULT_PROJECT_ID,
) -> list[SemanticEntry]:
    await _validate_scope(services, project_id)
    entries = await services.store.list_semantic_entries(
        kind=kind, dataset_name=dataset_name, endorsed_only=bool(endorsed), project_id=project_id
    )
    if endorsed is False:
        entries = [e for e in entries if not e.endorsed]
    return entries


@router.post(
    "/semantic",
    response_model=SemanticEntry,
    status_code=201,
    dependencies=[Depends(require_role("analyst"))],
)
async def create(
    body: SemanticEntryCreate, services: ServicesDep, project_id: str = DEFAULT_PROJECT_ID
) -> SemanticEntry:
    await _validate_scope(services, project_id, active=True)
    _validate_global(project_id, body.kind, body.dataset_name, body.sql_expression)
    try:
        return await create_entry(services.store, body, project_id=project_id)
    except DuplicateNameError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch(
    "/semantic/{entry_id}",
    response_model=SemanticEntry,
    dependencies=[Depends(require_role("analyst"))],
)
async def update(
    entry_id: str,
    body: SemanticEntryPatch,
    services: ServicesDep,
    project_id: str = DEFAULT_PROJECT_ID,
) -> SemanticEntry:
    await _validate_scope(services, project_id, active=True)
    current = await _entry_or_404(services, entry_id, project_id)
    _validate_global(project_id, body.kind or current.kind, body.dataset_name, body.sql_expression)
    try:
        entry = await patch_entry(services.store, entry_id, body)
    except DuplicateNameError as exc:
        raise HTTPException(409, str(exc)) from exc
    if entry is None:
        raise HTTPException(404, "semantic entry not found")
    return entry


@router.delete(
    "/semantic/{entry_id}",
    status_code=204,
    dependencies=[Depends(require_role("analyst"))],
)
async def delete(
    entry_id: str, services: ServicesDep, project_id: str = DEFAULT_PROJECT_ID
) -> Response:
    await _validate_scope(services, project_id, active=True)
    await _entry_or_404(services, entry_id, project_id)
    if not await services.store.delete_semantic_entry(entry_id):
        raise HTTPException(404, "semantic entry not found")
    return Response(status_code=204)


@router.post(
    "/runs/{run_id}/endorse",
    response_model=SemanticEntry | Playbook,
    status_code=201,
    dependencies=[Depends(require_role("analyst"))],
)
async def endorse(
    run_id: str,
    services: ServicesDep,
    project: ProjectDep,
    runs: RunsDep,
    body: EndorseRunRequest | None = None,
) -> SemanticEntry | Playbook:
    """Endorse executed SQL or explicitly endorse a multi-step workflow without a SQL entry."""
    await services.require_project(project.id, active=True)
    run = await _run_or_404(services, run_id, project.id)
    request = body or EndorseRunRequest()
    if request.playbook_only:
        if run.status != "completed":
            raise HTTPException(409, "only completed runs can be endorsed")
        draft = await runs.reflector.build_playbook(run, request.name or "Endorsed workflow")
        if draft is None:
            raise HTTPException(409, "a playbook needs at least three successful tool steps")
        await runs.reflector.save_playbook(draft)
        saved = next(
            (
                item
                for item in await services.store.list_playbooks(project.id)
                if item.id == draft.id
            ),
            None,
        )
        if saved is None:
            raise HTTPException(409, "the project no longer accepts playbook drafts")
        await runs.bus.publish(
            run_id, "run_endorsed", {"playbook_id": draft.id, "name": draft.name}
        )
        return saved
    try:
        entry = await endorse_run(services.store, run_id, request)
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc
    except (EndorseError, DuplicateNameError) as exc:
        raise HTTPException(409, str(exc)) from exc
    await runs.bus.publish(run_id, "run_endorsed", {"semantic_id": entry.id, "name": entry.name})
    runs.reflector.submit(runs.reflector.on_endorsement(run, entry.name))
    return entry
