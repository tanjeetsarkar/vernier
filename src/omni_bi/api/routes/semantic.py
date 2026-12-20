"""Semantic layer (`/v1/semantic`) CRUD and 1-click run endorsement (`/v1/runs/{id}/endorse`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response

from omni_bi.api.deps import ServicesDep
from omni_bi.models import (
    EndorseRunRequest,
    SemanticEntry,
    SemanticEntryCreate,
    SemanticEntryPatch,
    SemanticKind,
)
from omni_bi.semantic import EndorseError, create_entry, endorse_run, patch_entry
from omni_bi.store.base import DuplicateNameError

router = APIRouter(tags=["semantic"])


@router.get("/semantic", response_model=list[SemanticEntry])
async def list_entries(
    services: ServicesDep,
    kind: SemanticKind | None = None,
    dataset_name: str | None = None,
    endorsed: Annotated[bool | None, Query(description="true: endorsed only")] = None,
) -> list[SemanticEntry]:
    entries = await services.store.list_semantic_entries(
        kind=kind, dataset_name=dataset_name, endorsed_only=bool(endorsed)
    )
    if endorsed is False:
        entries = [e for e in entries if not e.endorsed]
    return entries


@router.post("/semantic", response_model=SemanticEntry, status_code=201)
async def create(body: SemanticEntryCreate, services: ServicesDep) -> SemanticEntry:
    try:
        return await create_entry(services.store, body)
    except DuplicateNameError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/semantic/{entry_id}", response_model=SemanticEntry)
async def update(entry_id: str, body: SemanticEntryPatch, services: ServicesDep) -> SemanticEntry:
    try:
        entry = await patch_entry(services.store, entry_id, body)
    except DuplicateNameError as exc:
        raise HTTPException(409, str(exc)) from exc
    if entry is None:
        raise HTTPException(404, "semantic entry not found")
    return entry


@router.delete("/semantic/{entry_id}", status_code=204)
async def delete(entry_id: str, services: ServicesDep) -> Response:
    if not await services.store.delete_semantic_entry(entry_id):
        raise HTTPException(404, "semantic entry not found")
    return Response(status_code=204)


@router.post("/runs/{run_id}/endorse", response_model=SemanticEntry, status_code=201)
async def endorse(
    run_id: str, services: ServicesDep, body: EndorseRunRequest | None = None
) -> SemanticEntry:
    """Promote a completed run's executed DuckDB SQL into an `endorsed_query` entry."""
    try:
        return await endorse_run(services.store, run_id, body or EndorseRunRequest())
    except KeyError as exc:
        raise HTTPException(404, "run not found") from exc
    except (EndorseError, DuplicateNameError) as exc:
        raise HTTPException(409, str(exc)) from exc
