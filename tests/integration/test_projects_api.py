"""Project API scoping, archival, source sharing, and naming audit."""

from collections.abc import Callable

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from tests.integration.conftest import runs_of


async def test_project_linking_filters_search_and_starter_data(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/projects", json={})
    assert response.status_code == 201
    project = response.json()
    assert project["name"] == "Untitled Project" and not project["name_locked"]
    scope = {"project_id": project["id"]}
    [dataset] = (await client.get("/v1/datasets")).json()
    document = (await client.get("/v1/documents")).json()[0]
    assert (await client.get("/v1/datasets", params=scope)).json() == []
    assert (await client.get(f"/v1/documents/{document['id']}", params=scope)).status_code == 404

    link = f"/v1/projects/{project['id']}/sources"
    for source in (document, dataset, document):
        response = await client.post(link, json={"source_id": source["id"]})
        assert response.status_code == 201, response.text
    assert (await client.get("/v1/datasets", params=scope)).json() == [dataset]
    hits = (
        await client.get("/v1/documents", params=scope | {"q": document["title"], "limit": 1})
    ).json()
    assert [hit["doc_id"] for hit in hits] == [document["id"]]
    assert (await client.get(f"/v1/projects/{project['id']}")).json()["source_count"] == 2
    assert (await client.delete(f"{link}/{dataset['id']}")).status_code == 204
    assert (await client.get("/v1/datasets")).json() == [dataset]
    state = (await client.get("/v1/workspace/starter-state", params=scope)).json()
    assert [d["source_id"] for d in state["digests"]] == [document["id"]]
    assert dataset["name"] not in str(state)

    assert (
        await client.patch(f"/v1/projects/{project['id']}", json={"status": "archived"})
    ).status_code == 200
    assert (await client.post("/v1/threads", json=scope)).status_code == 409
    assert (await client.get("/v1/projects", params={"status": "archived"})).json()[0][
        "id"
    ] == project["id"]
    assert (
        await client.patch(f"/v1/projects/{project['id']}", json={"status": "active"})
    ).status_code == 200
    assert (await client.get(f"/v1/documents/{document['id']}", params=scope)).status_code == 200


async def test_name_undo_and_global_knowledge_are_scoped(
    client: httpx.AsyncClient, use_script: Callable[[list[MockTurn]], MockLLMClient]
) -> None:
    llm = use_script([MockTurn(content="One answer."), MockTurn(content="Another answer.")])
    body = {"kind": "glossary", "name": "custom_kpi", "description": "Private sales formula"}
    assert (await client.post("/v1/semantic", json=body)).status_code == 201
    global_scope = {"project_id": "global"}
    global_entry = body | {"name": "standard_kpi", "description": "Shared definition"}
    assert (
        await client.post("/v1/semantic", params=global_scope, json=global_entry)
    ).status_code == 201
    draft = global_entry | {"name": "draft_kpi", "endorsed": False}
    assert (await client.post("/v1/semantic", params=global_scope, json=draft)).status_code == 201

    project = (await client.post("/v1/projects")).json()
    scope = {"project_id": project["id"]}
    path = f"/v1/projects/{project['id']}"
    thread = (await client.post("/v1/threads", json=scope)).json()
    run_url = f"/v1/threads/{thread['id']}/runs"
    assert (await client.post(run_url, json={"prompt": "Unscoped run"})).status_code == 404

    first = await client.post(run_url, params=scope, json={"prompt": "Analyze city transit costs"})
    assert first.status_code == 202, first.text
    run_id = first.json()["id"]
    await runs_of(client).wait(run_id)
    assert (await client.get(f"/v1/runs/{run_id}/events")).status_code == 404
    assert "run_completed" in (await client.get(f"/v1/runs/{run_id}/stream", params=scope)).text
    assert (await client.get(path)).json()["name"] == "Analyze City Transit Costs"
    assert all(
        word not in llm.calls[0][0][0]["content"]
        for word in ("sample_sales", "custom_kpi", "standard_kpi")
    )

    [rename] = (await client.get(f"{path}/adaptations")).json()
    assert rename["evidence_run_ids"] == [run_id]
    restored = await client.post(f"/v1/adaptations/{rename['id']}/rollback")
    assert restored.status_code == 200 and restored.json()["status"] == "rolled_back"
    assert (await client.get(path)).json()["name"] == "Untitled Project"

    updated = await client.patch(
        path, json={"name": "Locked Project", "include_global_knowledge": True}
    )
    assert updated.json()["name_locked"]
    second = await client.post(run_url, params=scope, json={"prompt": "Review policy metrics"})
    await runs_of(client).wait(second.json()["id"])
    prompt = llm.calls[-1][0][0]["content"]
    assert "standard_kpi" in prompt and "draft_kpi" not in prompt and "custom_kpi" not in prompt
    assert (await client.get(path)).json()["name"] == "Locked Project"
