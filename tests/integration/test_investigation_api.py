"""Investigation canvas, reversible evidence, and transform job API across project scopes."""

from datetime import timedelta
from typing import ClassVar

import httpx
from pydantic import BaseModel, ConfigDict

from omni_bi.investigation.manager import InvestigationManager
from omni_bi.investigation_models import (
    CanonicalEntity,
    EntityCandidate,
    EntitySchema,
    Statement,
    TransformJob,
    TransformResult,
)
from omni_bi.models import WorkspaceSettings, utcnow
from omni_bi.plugins.protocols import PluginContext
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.services import Services
from omni_bi.source_acquisition import record_block
from omni_bi.telemetry import SourceTelemetry
from tests.helpers import Route

PRJ = "/v1/projects/prj_default"


async def create(client: httpx.AsyncClient, name: str, path: str = PRJ) -> str:
    response = await client.post(
        f"{path}/entities",
        json={
            "schema_type": "Organization",
            "primary_name": name,
            "country": "IN",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_canvas_preserves_pins_and_reversible_project_statements(
    client: httpx.AsyncClient,
) -> None:
    a, b, c = [await create(client, name) for name in ["Rainworks", "Leafworks", "Metro Supply"]]
    pin = await client.patch(
        f"{PRJ}/canvas",
        json={
            "nodes": [{"entity_id": a, "x": 140, "y": 25, "pinned": True}],
        },
    )
    assert pin.status_code == 200, pin.text
    assert next(node for node in pin.json()["nodes"] if node["entity_id"] == a)["pinned"]
    for entity, value in [(a, "1 Park Street"), (b, "4 River Street")]:
        response = await client.post(
            f"{PRJ}/entities/{entity}/statements",
            json={
                "prop": "address",
                "value": value,
            },
        )
        assert response.status_code == 201, response.text
    judgements = "/v1/entities/judgements"
    assert (
        await client.post(
            judgements,
            json={
                "entity_a": a,
                "entity_b": b,
                "decision": "POSITIVE",
            },
        )
    ).status_code == 200
    assert (
        await client.post(
            judgements,
            json={
                "entity_a": b,
                "entity_b": c,
                "decision": "NEGATIVE",
            },
        )
    ).status_code == 200
    rejected = await client.post(
        judgements,
        json={
            "entity_a": a,
            "entity_b": c,
            "decision": "POSITIVE",
        },
    )
    assert rejected.status_code == 409
    conflicted = (await client.get(f"{PRJ}/entities/{a}/contradictions")).json()
    assert {item["value"] for item in conflicted} == {"1 Park Street", "4 River Street"}
    assert (await client.delete(f"{judgements}/{a}/{b}")).status_code == 204
    assert (await client.get(f"{PRJ}/entities/{a}/contradictions")).json() == []
    canvas = (await client.get(f"{PRJ}/canvas")).json()
    assert canvas["resolution_groups"][a] != canvas["resolution_groups"][b]
    assert set(canvas["evidence_dates"]) == {a, b}
    assert next(node for node in canvas["nodes"] if node["entity_id"] == a)["x"] == 140
    second = (await client.post("/v1/projects", json={})).json()["id"]
    other = f"/v1/projects/{second}"
    assert (await client.get(f"{other}/canvas")).json()["entities"] == []
    assert (await client.get(f"{other}/entities/{a}/statements")).status_code == 404


async def test_manual_board_link_requires_distinct_nodes_in_project(
    client: httpx.AsyncClient,
) -> None:
    a, b = [await create(client, name) for name in ["Rainworks", "Leafworks"]]
    other = (await client.post("/v1/projects", json={})).json()["id"]
    outside = await create(client, "Town Library", f"/v1/projects/{other}")
    path = f"{PRJ}/links"
    link = {"source_entity_id": a, "target_entity_id": b, "relation": "  operates "}
    response = await client.post(path, json=link)
    assert response.status_code == 201
    saved = response.json()
    assert saved["relation"] == "operates"
    assert saved["epistemic_status"] == "inferred"
    assert (await client.post(path, json={**link, "target_entity_id": a})).status_code == 409
    assert (await client.post(path, json={**link, "target_entity_id": outside})).status_code == 404
    assert (
        await client.post(path, json={**link, "epistemic_status": "verified"})
    ).status_code == 422
    assert (await client.get(f"{PRJ}/canvas")).json()["links"] == [saved]


class MockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FixtureTransform:
    name = "fixture_transform"
    description = "Return a recorded investigative result."
    input_schemas: ClassVar[tuple[EntitySchema, ...]] = ("Organization",)
    InputSchema = MockInput
    cache_ttl_seconds = 5
    version = "1"
    uses_web = False

    def __init__(self) -> None:
        self.calls = 0

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: MockInput
    ) -> TransformResult:
        self.calls += 1
        now = utcnow()
        return TransformResult(
            entities=[
                EntityCandidate(
                    id="external", primary_name="Town Library", schema_type="Organization"
                )
            ],
            statements=[
                Statement(
                    id="observation",
                    entity_id="external",
                    prop="name",
                    value="Town Library",
                    source_dataset="fixture",
                    first_seen=now,
                    last_seen=now,
                ),
                Statement(
                    id="seed_description",
                    entity_id=entity.id,
                    prop="status",
                    value="current",
                    source_dataset="fixture",
                    first_seen=now,
                    last_seen=now,
                ),
            ],
        )


class BlockedFixtureTransform(FixtureTransform):
    name = "fixture_blocked"
    uses_web = True
    url = "https://news.example.com/public-catalog"

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: MockInput
    ) -> TransformResult:
        self.calls += 1
        outcome = await ctx.acquisition.acquire(self.url)
        block = await record_block(ctx, self.url, outcome)
        return TransformResult(blocked_source_ids=[block.id])


async def test_transform_block_demotes_only_recommendations_without_bypassing_consent(
    client: httpx.AsyncClient, services: Services, fetch_routes: dict[str, Route]
) -> None:
    blocked, healthy = BlockedFixtureTransform(), FixtureTransform()
    services.registry.register(blocked, "builtin")
    services.registry.register(healthy, "builtin")
    fetch_routes[blocked.url] = (403, {}, b"Login required")
    entity = await create(client, "Town Library")
    request = {"entity_id": entity, "plugin_name": blocked.name}
    path = f"{PRJ}/transforms/run"

    async def recommendations() -> list[str]:
        response = await client.get(f"{PRJ}/entities/{entity}/transforms")
        assert response.status_code == 200, response.text
        return [entry["name"] for entry in response.json()]

    assert blocked.name not in await recommendations()
    assert (await client.post(path, json=request)).status_code == 409
    assert blocked.calls == 0
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    key = f"plugin:{blocked.name}"
    for _ in range(4):
        await services.store.record_source_call(
            DEFAULT_PROJECT_ID, key, "Organization", "blocked", 2
        )
    await services.store.record_source_call(
        DEFAULT_PROJECT_ID, f"plugin:{healthy.name}", "Organization", "success", 2
    )
    ranked = await recommendations()
    assert ranked[0] == healthy.name and blocked.name in ranked

    for _ in range(2):
        job = await client.post(path, json=request)
        assert job.status_code == 202, job.text
        stream = await client.get(f"{PRJ}/transforms/{job.json()['id']}/stream")
        assert "event: transform_completed" in stream.text
        assert blocked.name not in await recommendations()
    response = await client.get(f"{PRJ}/learning/sources")
    assert response.status_code == 200, response.text
    source = SourceTelemetry.model_validate(
        next(row for row in response.json() if row["source_key"] == key)
    )
    assert (blocked.calls, source.total_calls, source.blocked_calls, source.demoted) == (
        2,
        6,
        6,
        True,
    )
    assert source.entity_type == "Organization"
    other = (await client.post("/v1/projects", json={})).json()["id"]
    assert (await client.get(f"/v1/projects/{other}/learning/sources")).json() == []


async def test_job_replay_cache_scope_and_ttl(
    client: httpx.AsyncClient, services: Services
) -> None:
    fixture = FixtureTransform()
    services.registry.register(fixture, "builtin")
    assert fixture.name not in services.registry.callable_names()
    manager: InvestigationManager = client.app.state.investigation  # type: ignore[attr-defined]
    now = utcnow()
    manager._clock = lambda: now
    entity = await create(client, "Metro Outreach")

    async def job(path: str, entity_id: str) -> str:
        response = await client.post(
            f"{path}/transforms/run",
            json={
                "entity_id": entity_id,
                "plugin_name": fixture.name,
            },
        )
        assert response.status_code == 202, response.text
        job_path = f"{path}/transforms/{response.json()['id']}"
        stream = await client.get(f"{job_path}/stream")
        assert "id: 1\nevent: transform_queued" in stream.text
        assert "id: 2\nevent: transform_running" in stream.text
        assert "id: 3\nevent: transform_completed" in stream.text, stream.text
        return job_path

    first = await job(PRJ, entity)
    replay = await client.get(f"{first}/stream", headers={"Last-Event-ID": "2"})
    assert (
        "event: transform_running" not in replay.text
        and "event: transform_completed" in replay.text
    )
    same_name = await create(client, "Metro Outreach")
    second = await job(PRJ, same_name)
    second_result = (await client.get(second)).json()
    assert second_result["cache_hit"]
    assert {
        item["entity_id"]
        for item in second_result["result"]["statements"]
        if item["prop"] == "status"
    } == {same_name}
    assert fixture.calls == 1
    [before_expiry] = await services.store.list_source_telemetry(DEFAULT_PROJECT_ID)
    assert before_expiry.total_calls == 1
    now += timedelta(seconds=5)
    third = await job(PRJ, entity)
    assert not (await client.get(third)).json()["cache_hit"]
    assert fixture.calls == 2
    other_project = (await client.post("/v1/projects", json={})).json()["id"]
    other = f"/v1/projects/{other_project}"
    assert (await client.get(f"{other}/transforms/{first.split('/')[-1]}")).status_code == 404
    second_entity = await create(client, "Metro Outreach", other)
    external = (await client.get(await job(other, second_entity))).json()["result"]["entities"][0][
        "id"
    ]
    assert (await client.get(f"{PRJ}/entities/{external}/statements")).status_code == 404


async def test_blocked_node_manual_clip_updates_the_canvas(
    client: httpx.AsyncClient, fetch_routes: dict[str, Route]
) -> None:
    source = "https://news.example.com/city"
    fetch_routes[source] = (402, {"content-type": "text/html"}, b"<html>Subscriber only</html>")
    ingested = await client.post(
        "/v1/ingest", json={"plugin": "web_url", "params": {"url": source}}
    )
    node_id = ingested.json()["blocked_sources"][0]["id"]
    assert (await client.get(f"{PRJ}/canvas")).json()["nodes"][0]["ui_state"] == "paywall"
    result = await client.post(
        f"{PRJ}/nodes/{node_id}/manual-clip",
        files={
            "html": (None, "<p>Local evidence supplied by the researcher.</p>"),
        },
    )
    assert result.status_code == 200, result.text
    [node] = (await client.get(f"{PRJ}/canvas")).json()["nodes"]
    assert node["ui_state"] == "normal"
    assert node["ui_meta"]["clip_sha256"] == result.json()["source"]["clip_sha256"]


async def test_recovered_job_records_a_durable_failure(
    client: httpx.AsyncClient,
    services: Services,
) -> None:
    entity = await create(client, "Interrupted survey")
    job = TransformJob(
        id="job_interrupted",
        project_id="prj_default",
        entity_id=entity,
        plugin_name="fixture_transform",
        params_hash="fixture",
        status="queued",
        started_at=utcnow(),
    )
    await services.store.add_transform_job(job)
    await services.store.transition_transform_job(
        job.model_copy(update={"status": "running"}), "queued"
    )
    await services.store.recover_transform_jobs()
    path = f"{PRJ}/transforms/{job.id}"
    resumed = (await client.get(path)).json()
    assert resumed["status"] == "failed" and "server restart" in resumed["error"]
    events = (await client.get(f"{path}/stream?after=2")).text
    assert "id: 3\nevent: transform_failed" in events
