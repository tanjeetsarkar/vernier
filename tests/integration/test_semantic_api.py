"""M6: semantic CRUD API and 1-click endorsement feeding later runs' system prompt."""

from __future__ import annotations

from collections.abc import Callable

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from tests.integration.conftest import runs_of

Install = Callable[[list[MockTurn]], MockLLMClient]
SQL = "SELECT region, SUM(revenue) AS revenue FROM sample_sales GROUP BY region ORDER BY region"


async def _run(client: httpx.AsyncClient, thread_id: str, prompt: str) -> str:
    response = await client.post(f"/v1/threads/{thread_id}/runs", json={"prompt": prompt})
    run_id = response.json()["id"]
    await runs_of(client).wait(run_id)
    return run_id


async def test_semantic_crud(client: httpx.AsyncClient) -> None:
    body = {"kind": "metric", "name": "net_revenue", "description": "Revenue net of returns"}
    created = await client.post("/v1/semantic", json=body)
    assert created.status_code == 201
    entry = created.json()
    assert entry["id"].startswith("sem_") and entry["endorsed"] is True
    assert (await client.post("/v1/semantic", json=body)).status_code == 409
    assert (await client.post("/v1/semantic", json=body | {"bogus": 1})).status_code == 422

    patched = await client.patch(f"/v1/semantic/{entry['id']}", json={"endorsed": False})
    assert patched.status_code == 200 and patched.json()["endorsed"] is False
    assert (await client.get("/v1/semantic", params={"endorsed": True})).json() == []
    assert len((await client.get("/v1/semantic", params={"endorsed": False})).json()) == 1
    assert (await client.delete(f"/v1/semantic/{entry['id']}")).status_code == 204
    assert (await client.delete(f"/v1/semantic/{entry['id']}")).status_code == 404
    assert (await client.patch("/v1/semantic/sem_x", json={})).status_code == 404


async def test_endorsed_run_is_injected_into_later_runs(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    llm = use_script(
        [
            MockTurn(tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": SQL}}]),
            MockTurn(content="Revenue by region measured."),
            MockTurn(content="Second answer."),
        ]
    )
    thread = (await client.post("/v1/threads", json={"title": "t"})).json()
    first = await _run(client, thread["id"], "Revenue by region")

    endorsed = await client.post(f"/v1/runs/{first}/endorse", json={})
    assert endorsed.status_code == 201, endorsed.text
    entry = endorsed.json()
    assert entry["kind"] == "endorsed_query" and entry["sql_expression"] == SQL
    assert entry["name"] == "revenue_by_region" and entry["dataset_name"] == "sample_sales"
    assert entry["source_run_id"] == first
    again = (await client.post(f"/v1/runs/{first}/endorse")).json()
    assert again["name"] == "revenue_by_region_2"

    await _run(client, thread["id"], "And next quarter?")
    messages, _tools = llm.calls[-1]
    assert "revenue_by_region [endorsed_query]" in messages[0]["content"]
    assert SQL in messages[0]["content"]
    assert [m["content"] for m in messages[1:3]] == [
        "Revenue by region",
        "Revenue by region measured.",
    ]


async def test_endorse_requires_completed_run_with_sql(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script([MockTurn(content="No SQL here.")])
    thread = (await client.post("/v1/threads", json={"title": "t"})).json()
    run_id = await _run(client, thread["id"], "Hello")
    response = await client.post(f"/v1/runs/{run_id}/endorse")
    assert response.status_code == 409 and "duckdb_sql" in response.json()["detail"]
    assert (await client.post("/v1/runs/run_missing/endorse")).status_code == 404
