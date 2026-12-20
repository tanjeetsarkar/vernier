"""Project canvas, claim evidence, reversible identity and transform queues."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from PIL import Image

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.api.routes.ingest import receive_manual_clip
from omni_bi.investigation.manager import InvestigationManager
from omni_bi.investigation.preview import image_thumbnail
from omni_bi.investigation_models import (
    CanonicalEntity,
    CanvasPatch,
    CanvasView,
    EntityFields,
    EntityLink,
    JudgementInput,
    LinkInput,
    ResolutionCandidate,
    ResolutionJudgement,
    Statement,
    StatementInput,
    TransformJob,
    TransformRequest,
    TransformResult,
)
from omni_bi.manual_clip import ManualClipResponse
from omni_bi.models import new_id, utcnow
from omni_bi.plugins.registry import PluginInfo
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError

router = APIRouter(tags=["investigation"])
PROJECT = "/projects/{project_id}"


def get_investigation(request: Request) -> InvestigationManager:
    return request.app.state.investigation


InvestigationDep = Annotated[InvestigationManager, Depends(get_investigation)]


@router.get(PROJECT + "/canvas", response_model=CanvasView)
async def canvas(
    project_id: str, services: ServicesDep, investigation: InvestigationDep
) -> CanvasView:
    await services.require_project(project_id)
    return await investigation.store.read_canvas(project_id)


@router.patch(PROJECT + "/canvas", response_model=CanvasView)
async def patch_canvas(
    project_id: str, body: CanvasPatch, investigation: InvestigationDep
) -> CanvasView:
    await investigation.store.patch_canvas(project_id, body)
    return await investigation.store.read_canvas(project_id)


@router.post(PROJECT + "/entities", response_model=CanonicalEntity, status_code=201)
async def create_entity(
    project_id: str, body: EntityFields, investigation: InvestigationDep
) -> CanonicalEntity:
    return await investigation.create_entity(project_id, body)


@router.get(PROJECT + "/entities/{entity_id}/transforms", response_model=list[PluginInfo])
async def recommended_transforms(
    project_id: str,
    entity_id: str,
    investigation: InvestigationDep,
) -> list[PluginInfo]:
    return await investigation.recommend_transforms(project_id, entity_id)


@router.post(PROJECT + "/links", response_model=EntityLink, status_code=201)
async def add_link(
    project_id: str,
    body: LinkInput,
    investigation: InvestigationDep,
) -> EntityLink:
    if body.source_entity_id == body.target_entity_id:
        raise ProjectConflictError("choose two different nodes")
    link = EntityLink(
        id=new_id("lnk"),
        source_entity_id=body.source_entity_id,
        target_entity_id=body.target_entity_id,
        relation=body.relation.strip(),
        epistemic_status=body.epistemic_status,
    )
    await investigation.apply_evidence(project_id, TransformResult(links=[link]))
    return link


@router.get(PROJECT + "/nodes/{entity_id}/thumbnail", response_class=Response)
async def thumbnail(
    project_id: str,
    entity_id: str,
    investigation: InvestigationDep,
    services: ServicesDep,
) -> Response:
    entity = await investigation.require_entity(project_id, entity_id)
    document = (
        await services.store.get_document(entity.source_document_id, project_id=project_id)
        if entity.source_document_id is not None
        else None
    )
    digest = document.metadata.get("raw_blob") if document is not None else None
    if not isinstance(digest, str):
        raise SourceNotFoundError("node has no project-linked image")
    try:
        data = await asyncio.to_thread(image_thumbnail, services.blobs.path_for(digest))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise SourceNotFoundError("node has no supported image preview") from exc
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get(PROJECT + "/entities/{entity_id}/statements", response_model=list[Statement])
async def statements(
    project_id: str, entity_id: str, investigation: InvestigationDep
) -> list[Statement]:
    return await investigation.store.read_statements(project_id, entity_id)


@router.post(
    PROJECT + "/entities/{entity_id}/statements", response_model=Statement, status_code=201
)
async def add_statement(
    project_id: str,
    entity_id: str,
    body: StatementInput,
    investigation: InvestigationDep,
) -> Statement:
    await investigation.require_entity(project_id, entity_id)
    now = utcnow()
    entry = Statement(
        id=new_id("stmt"),
        entity_id=entity_id,
        first_seen=now,
        last_seen=now,
        source_dataset="manual",
        prop=body.prop,
        value=body.value,
    )
    await investigation.apply_evidence(project_id, TransformResult(statements=[entry]))
    return next(
        item
        for item in await investigation.store.read_statements(project_id, entity_id)
        if item.id == entry.id
    )


@router.get(PROJECT + "/entities/{entity_id}/contradictions", response_model=list[Statement])
async def contradictions(
    project_id: str, entity_id: str, investigation: InvestigationDep
) -> list[Statement]:
    return [
        statement
        for statement in await investigation.store.read_statements(project_id, entity_id)
        if statement.opinion_state == "contested"
    ]


@router.get(
    PROJECT + "/entities/{entity_id}/resolution-candidates",
    response_model=list[ResolutionCandidate],
)
async def resolution_candidates(
    project_id: str, entity_id: str, investigation: InvestigationDep
) -> list[ResolutionCandidate]:
    return [
        ResolutionCandidate(entity_id=item.entity_id, score=item.score, reason=item.reason)
        for item in await investigation.find_candidates(project_id, entity_id)
    ]


@router.post("/entities/judgements", response_model=ResolutionJudgement)
async def set_judgement(
    body: JudgementInput, project: ProjectDep, investigation: InvestigationDep
) -> ResolutionJudgement:
    a, b = sorted((body.entity_a, body.entity_b))
    result = ResolutionJudgement(
        entity_a=a, entity_b=b, decision=body.decision, reason=body.reason, decided_at=utcnow()
    )
    await investigation.store.set_judgement(project.id, result)
    return result


@router.delete("/entities/judgements/{entity_a}/{entity_b}", status_code=204)
async def undo_judgement(
    entity_a: str, entity_b: str, project: ProjectDep, investigation: InvestigationDep
) -> Response:
    if not await investigation.store.delete_judgement(project.id, entity_a, entity_b):
        raise SourceNotFoundError("resolution judgement not found in project")
    return Response(status_code=204)


@router.post(PROJECT + "/nodes/{entity_id}/manual-clip", response_model=ManualClipResponse)
async def node_manual_clip(
    project_id: str,
    entity_id: str,
    request: Request,
    services: ServicesDep,
) -> ManualClipResponse:
    return await receive_manual_clip(project_id, request, services, blocked_id=entity_id)


@router.post(PROJECT + "/transforms/run", response_model=TransformJob, status_code=202)
async def start_transform(
    project_id: str, body: TransformRequest, investigation: InvestigationDep
) -> TransformJob:
    try:
        return await investigation.enqueue(project_id, body)
    except ProjectConflictError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(PROJECT + "/transforms/{job_id}", response_model=TransformJob)
async def get_transform(
    project_id: str, job_id: str, investigation: InvestigationDep
) -> TransformJob:
    return await investigation.require_job(project_id, job_id)


@router.get(PROJECT + "/transforms/{job_id}/stream")
async def transform_stream(
    project_id: str,
    job_id: str,
    investigation: InvestigationDep,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[int | None, Header(ge=0)] = None,
) -> StreamingResponse:
    job = await investigation.require_job(project_id, job_id)

    async def frames() -> AsyncIterator[str]:
        async for event in investigation.events(job, max(after, last_event_id or 0)):
            if event is None:
                yield ": keepalive\n\n"
            else:
                yield f"id: {event.seq}\nevent: {event.event}\ndata: {event.job.model_dump_json()}\n\n"

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
