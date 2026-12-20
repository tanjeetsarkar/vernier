"""`GET /v1/documents` — list or hybrid-search ingested documents."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import Document, SearchHit

router = APIRouter(tags=["sources"])


@router.get("/documents", response_model=list[Document] | list[SearchHit])
async def list_documents(
    services: ServicesDep,
    project: ProjectDep,
    q: Annotated[
        str | None, Query(max_length=500, description="Hybrid keyword + semantic search")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Document] | list[SearchHit]:
    if q:
        try:
            embedding: list[float] | None = (await services.llm.embed([q]))[0]
        except Exception:
            embedding = None
        return await services.store.search_documents(
            q, embedding, min(limit, 50), project_id=project.id
        )
    return await services.store.list_documents(limit=limit, offset=offset, project_id=project.id)


@router.get("/documents/{doc_id}", response_model=Document)
async def get_document(doc_id: str, services: ServicesDep, project: ProjectDep) -> Document:
    doc = await services.store.get_document(doc_id, project_id=project.id)
    if doc is None:
        raise HTTPException(404, "document not found")
    return doc
