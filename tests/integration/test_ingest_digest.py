"""Ingest returns digests; the empty-thread starter state mixes data and documents."""

from __future__ import annotations

import httpx


async def test_upload_returns_digests_and_digest_route(client: httpx.AsyncClient) -> None:
    csv = b"day,store,amount\n2025-01-01,North,10.5\n2025-01-02,South,7\n2025-01-03,North,\n"
    response = await client.post(
        "/v1/ingest/upload",
        files={"file": ("q3_sales.csv", csv)},
        data={"plugin": "local_dataset"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    [digest] = body["digests"]
    assert digest["source_id"] == body["datasets"][0]["id"]
    assert digest["headline_view"]["kind"] == "kpi_strip"
    assert any("amount (33% empty)" in b for b in digest["bullets"])

    stored = await client.get(f"/v1/sources/{digest['source_id']}/digest")
    assert stored.status_code == 200 and stored.json()["id"] == digest["id"]
    assert (await client.get("/v1/sources/ds_missing/digest")).status_code == 404


async def test_starter_state_surfaces_hybrid_chips(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/workspace/starter-state")
    assert response.status_code == 200
    state = response.json()
    kinds = [d["source_kind"] for d in state["digests"]]
    assert kinds[0] == "dataset" and "document" in kinds
    chips = state["starter_questions"]
    assert 3 <= len(chips) <= 5
    assert chips[0]["intent_hint"] == "hybrid"
    assert "`sample_sales`" in chips[0]["prompt"] and "revenue" in chips[0]["label"]
    assert len({c["label"] for c in chips}) == len(chips)
