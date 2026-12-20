"""Decision log with linked views and resolved evidence, plus direct view lookup."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import Citation, Decision, ViewSpec
from omni_bi.services import Services

router = APIRouter(tags=["decisions"])


class DecisionDetail(BaseModel):
    decision: Decision
    evidence: list[Citation]
    views: list[ViewSpec]


async def _evidence(services: Services, ids: list[str], project_id: str) -> list[Citation]:
    out: list[Citation] = []
    for evidence_id in ids:
        if evidence_id.startswith("doc_") and (
            doc := await services.store.get_document(evidence_id, project_id=project_id)
        ):
            out.append(
                Citation(id=doc.id, kind="document", title=doc.title, source_uri=doc.source_uri)
            )
        elif evidence_id.startswith("ds_") and (
            ds := await services.store.get_dataset(evidence_id, project_id=project_id)
        ):
            out.append(Citation(id=ds.id, kind="dataset", title=ds.name, source_uri=ds.source_uri))
        elif evidence_id.startswith("viz_") and (
            view := await services.store.get_view(evidence_id, project_id=project_id)
        ):
            out.append(Citation(id=view.id, kind="view", title=view.title))
    return out


@router.get("/decisions", response_model=list[Decision])
async def list_decisions(
    services: ServicesDep, project: ProjectDep, run_id: str | None = None
) -> list[Decision]:
    return await services.store.list_decisions(run_id, project_id=project.id)


@router.get("/decisions/{decision_id}", response_model=DecisionDetail)
async def get_decision(
    decision_id: str, services: ServicesDep, project: ProjectDep
) -> DecisionDetail:
    decision = await services.store.get_decision(decision_id)
    if decision is None or decision.project_id != project.id:
        raise HTTPException(404, "decision not found")
    views = [
        v for v in await services.store.list_views(decision.run_id) if v.id in decision.evidence_ids
    ]
    return DecisionDetail(
        decision=decision,
        evidence=await _evidence(services, decision.evidence_ids, project.id),
        views=views,
    )


@router.get("/views/{view_id}", response_model=ViewSpec)
async def get_view(view_id: str, services: ServicesDep, project: ProjectDep) -> ViewSpec:
    view = await services.store.get_view(view_id, project_id=project.id)
    if view is None:
        raise HTTPException(404, "view not found")
    return view
