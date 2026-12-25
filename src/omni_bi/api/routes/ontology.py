"""REST endpoints for typed domain ontology subgraphs and targeted entity expansion."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from omni_bi.api.deps import RunsDep, ServicesDep
from omni_bi.ontology.resolver import canonical_key, rank_subgraph
from omni_bi.ontology.schema import (
    CrossProjectLink,
    OntologyExpandRequest,
    OntologyExpandResponse,
    OntologySubgraphResponse,
)

router = APIRouter(tags=["ontology"])


@router.get("/projects/{project_id}/ontology", response_model=OntologySubgraphResponse)
async def get_project_ontology(
    project_id: str,
    services: ServicesDep,
    limit: int = Query(default=25, ge=1, le=100),
    types: str | None = None,
    focal_node_id: str | None = None,
    include_cross_project: bool = False,
) -> OntologySubgraphResponse:
    await services.require_project(project_id)
    entity_types = (
        [t.strip() for t in types.split(",") if t.strip()]
        if types
        else None
    )
    all_nodes = await services.store.list_ontology_nodes(project_id, entity_types=entity_types)
    all_edges = await services.store.list_ontology_edges(project_id)
    selected_nodes, selected_edges, focal = rank_subgraph(
        all_nodes,
        all_edges,
        limit=limit,
        entity_types=entity_types,
        focal_node_id=focal_node_id,
    )
    cross_links: list[CrossProjectLink] = []
    if include_cross_project and selected_nodes:
        keys = [canonical_key(n.label) for n in selected_nodes]
        cross_links = await services.store.find_cross_project_nodes(project_id, keys)
    return OntologySubgraphResponse(
        project_id=project_id,
        focal_node_id=focal,
        nodes=selected_nodes,
        edges=selected_edges,
        total_nodes=len(all_nodes),
        showing_count=len(selected_nodes),
        cross_project_links=cross_links,
    )


@router.post(
    "/projects/{project_id}/ontology/{node_id}/expand",
    response_model=OntologyExpandResponse,
    status_code=202,
)
async def expand_ontology_node(
    project_id: str,
    node_id: str,
    services: ServicesDep,
    runs: RunsDep,
    body: OntologyExpandRequest | None = None,
) -> OntologyExpandResponse:
    await services.require_project(project_id)
    node = await services.store.get_ontology_node(project_id, node_id)
    if node is None:
        raise HTTPException(404, "ontology node not found")

    thread_id: str
    if body is not None and body.thread_id is not None:
        thread = await services.store.get_thread(body.thread_id)
        if thread is None or thread.project_id != project_id:
            raise HTTPException(404, "thread not found")
        thread_id = thread.id
    else:
        created = await services.store.create_thread(
            f"Deep dive: {node.label}"[:200], project_id=project_id
        )
        thread_id = created.id

    prompt = (
        f'Research deeper on "{node.label}" ({node.entity_type}): gather key metrics, '
        "direct alternatives or competitors, supporting evidence, and strengths vs. risks, "
        "then update the living report and ontology."
    )
    run = await runs.start(thread_id, prompt, project_id=project_id)
    return OntologyExpandResponse(
        run_id=run.id,
        thread_id=thread_id,
        node_id=node.node_id,
        label=node.label,
        status=run.status,
    )
