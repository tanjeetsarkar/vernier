"""Tests for v1.1 domain ontology extractor, alias resolver, cross-project links, and API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.harness.llm import ChatResponse, MockLLMClient
from omni_bi.models import utcnow
from omni_bi.ontology import (
    OntologyEdge,
    OntologyNode,
    canonical_key,
    extract_triples_from_text,
    make_edge_id,
    make_node_id,
    triples_to_ontology,
)
from omni_bi.plugins.packs import get_pack_by_id
from omni_bi.services import Services
from tests.conftest import TEST_DIM


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


def test_canonical_key_normalization() -> None:
    assert canonical_key("Supabase, Inc.") == "supabase"
    assert canonical_key("SUPABASE™") == "supabase"
    assert canonical_key("Metformin® LLC") == "metformin"
    assert canonical_key("Amazon Web Services Corp.") == "amazon_web_services"


async def test_triple_extractor_caps_coerces_and_drops_bad_entries() -> None:
    captured: list[str] = []

    def responder(messages: list[dict[str, Any]], _tools: list[dict[str, Any]]) -> ChatResponse:
        captured.append(messages[-1]["content"])
        triples = [
            {
                "source": "Metformin",
                "source_type": "Subject",
                "relation": "TREATS",
                "target": "Type 2 Diabetes",
                "target_type": "UnknownType",
                "quote": "Metformin treats type 2 diabetes.",
            },
            {
                "source": "Metformin",
                "source_type": "Subject",
                "relation": "INVENTED_REL",
                "target": "Metformin™",  # self-loop after canonicalization -> dropped
                "target_type": "Subject",
                "quote": "dup",
            },
            *[
                {
                    "source": "Metformin",
                    "source_type": "Subject",
                    "relation": "HAS_RISK",
                    "target": f"Side Effect {i}",
                    "target_type": "Risk",
                    "quote": f"quote {i}",
                }
                for i in range(10)
            ],
        ]
        return ChatResponse(content=json.dumps({"triples": triples}))

    llm = MockLLMClient(responder=responder, embedding_dim=TEST_DIM)
    pharma = get_pack_by_id("pharma_medicine")
    assert pharma is not None

    extracted = await extract_triples_from_text("x" * 4_000, llm=llm, pack=pharma)
    assert len(captured[0]) == 2_500
    assert len(extracted) == 8
    assert extracted[0].target_type == "Attribute"
    assert extracted[0].relation == "TREATS"
    assert all(t.target != "Metformin™" for t in extracted)

    # Coercing unknown relation -> RELATED_TO and handling invalid JSON safely.
    bad_rel_llm = MockLLMClient(
        responder=lambda _m, _t: ChatResponse(
            content='{"triples": [{"source": "A", "source_type": "Org", "relation": "bogus", "target": "B", "target_type": "Foo"}]}'
        ),
        embedding_dim=TEST_DIM,
    )
    rel_out = await extract_triples_from_text("A relates to B", llm=bad_rel_llm, pack=pharma)
    assert rel_out[0].relation == "RELATED_TO"
    assert rel_out[0].source_type == "Attribute"

    broken_llm = MockLLMClient(
        responder=lambda _m, _t: ChatResponse(content="not valid json"),
        embedding_dim=TEST_DIM,
    )
    assert await extract_triples_from_text("text", llm=broken_llm, pack=pharma) == []


async def test_alias_dedup_merge_and_cross_project_bridging(
    client: httpx.AsyncClient, seeded: Services
) -> None:
    other = await seeded.store.create_project("Database Comparison")
    now = utcnow()

    n1 = OntologyNode(
        node_id=make_node_id("Organization", "Supabase"),
        project_id="prj_default",
        label="Supabase",
        entity_type="Organization",
        source_ids=["doc_1"],
        mention_count=2,
        updated_at=now,
    )
    n2 = OntologyNode(
        node_id=make_node_id("Subject", "Supabase, Inc."),
        project_id="prj_default",
        label="Supabase, Inc.",
        entity_type="Subject",
        summary="Open-source Postgres developer platform.",
        source_ids=["doc_2"],
        mention_count=1,
        updated_at=now,
    )
    neon = OntologyNode(
        node_id=make_node_id("Competitor", "Neon"),
        project_id="prj_default",
        label="Neon",
        entity_type="Competitor",
        source_ids=["doc_2"],
        mention_count=1,
        updated_at=now,
    )
    edge = OntologyEdge(
        edge_id=make_edge_id(n2.node_id, "COMPETES_WITH", neon.node_id),
        project_id="prj_default",
        source_node_id=n2.node_id,
        target_node_id=neon.node_id,
        relation="COMPETES_WITH",
        evidence_quote="Supabase, Inc. competes with Neon for serverless Postgres.",
        source_id="doc_2",
        created_at=now,
    )
    added_n, added_e, total = await seeded.store.upsert_ontology_graph(
        "prj_default", [n1, n2, neon], [edge]
    )
    assert added_n == 2 and added_e == 1 and total == 2

    # Second project holds the same canonical entity ("SUPABASE™") for cross-project bridging.
    other_supa = OntologyNode(
        node_id=make_node_id("Competitor", "SUPABASE™"),
        project_id=other.id,
        label="SUPABASE™",
        entity_type="Competitor",
        source_ids=["doc_9"],
        mention_count=1,
        updated_at=now,
    )
    await seeded.store.upsert_ontology_graph(other.id, [other_supa], [])

    resp = await client.get(
        "/v1/projects/prj_default/ontology", params={"include_cross_project": "true"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_nodes"] == 2
    assert body["showing_count"] == 2

    supa = next(n for n in body["nodes"] if n["label"] == "Supabase")
    assert supa["entity_type"] == "Subject"
    assert "Supabase, Inc." in supa["aliases"]
    assert supa["mention_count"] == 3
    assert set(supa["source_ids"]) == {"doc_1", "doc_2"}
    assert len(body["edges"]) == 1
    assert body["edges"][0]["source_node_id"] == supa["node_id"]

    # Cross-project link exposes matching entity in the other project without mixing nodes.
    assert len(body["cross_project_links"]) == 1
    link = body["cross_project_links"][0]
    assert link["canonical_key"] == "supabase"
    assert link["other_project_id"] == other.id
    assert link["other_project_name"] == "Database Comparison"


async def test_top_25_cap_type_filter_and_expand_endpoint(
    client: httpx.AsyncClient, seeded: Services
) -> None:
    now = utcnow()
    subject = OntologyNode(
        node_id=make_node_id("Subject", "Core Platform"),
        project_id="prj_default",
        label="Core Platform",
        entity_type="Subject",
        source_ids=["doc_1"],
        mention_count=10,
        updated_at=now,
    )
    nodes = [subject]
    edges: list[OntologyEdge] = []
    for i in range(39):
        etype = "Competitor" if i < 20 else "Risk"
        node = OntologyNode(
            node_id=make_node_id(etype, f"Entity {i:02d}"),
            project_id="prj_default",
            label=f"Entity {i:02d}",
            entity_type=etype,
            source_ids=["doc_1"],
            mention_count=40 - i,
            updated_at=now,
        )
        nodes.append(node)
        edges.append(
            OntologyEdge(
                edge_id=make_edge_id(subject.node_id, "RELATED_TO", node.node_id),
                project_id="prj_default",
                source_node_id=subject.node_id,
                target_node_id=node.node_id,
                relation="RELATED_TO",
                evidence_quote=f"quote {i}",
                source_id="doc_1",
                created_at=now,
            )
        )
    await seeded.store.upsert_ontology_graph("prj_default", nodes, edges)

    # Hard cap at 25 with focal Subject always included.
    resp = await client.get("/v1/projects/prj_default/ontology", params={"limit": 25})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_nodes"] == 40
    assert body["showing_count"] == 25
    assert body["focal_node_id"] == subject.node_id
    returned_ids = {n["node_id"] for n in body["nodes"]}
    assert subject.node_id in returned_ids
    assert all(
        e["source_node_id"] in returned_ids and e["target_node_id"] in returned_ids
        for e in body["edges"]
    )

    # Type filter narrows cleanly.
    risk_resp = await client.get(
        "/v1/projects/prj_default/ontology", params={"types": "Risk", "limit": 25}
    )
    assert risk_resp.status_code == 200
    risk_body = risk_resp.json()
    assert risk_body["total_nodes"] == 19
    assert all(n["entity_type"] == "Risk" for n in risk_body["nodes"])

    # Expand endpoint spawns a real run (202) and rejects missing nodes/projects (404).
    assert (
        await client.post("/v1/projects/prj_default/ontology/missing:node/expand")
    ).status_code == 404
    assert (
        await client.post(f"/v1/projects/prj_missing/ontology/{subject.node_id}/expand")
    ).status_code == 404

    expand = await client.post(f"/v1/projects/prj_default/ontology/{subject.node_id}/expand")
    assert expand.status_code == 202
    exp_body = expand.json()
    assert exp_body["node_id"] == subject.node_id
    assert exp_body["label"] == "Core Platform"
    assert exp_body["run_id"].startswith("run_")
    assert exp_body["thread_id"].startswith("thr_")

    # Verify triples_to_ontology helper produces valid canonical records.
    pack = get_pack_by_id("general")
    assert pack is not None
    mock = MockLLMClient(
        responder=lambda _m, _t: ChatResponse(
            content='{"triples": [{"source": "A", "source_type": "Subject", "relation": "COMPETES_WITH", "target": "B", "target_type": "Competitor", "quote": "A vs B"}]}'
        ),
        embedding_dim=TEST_DIM,
    )
    triples = await extract_triples_from_text("A vs B", llm=mock, pack=pack)
    t_nodes, t_edges = triples_to_ontology(triples, project_id="prj_default", source_id="doc_x")
    assert len(t_nodes) == 2 and len(t_edges) == 1
