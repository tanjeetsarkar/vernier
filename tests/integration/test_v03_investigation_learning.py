"""Run the v0.3 investigation and learning loop using only recorded local evidence."""

import hashlib
import json
from collections.abc import AsyncIterator
from io import BytesIO
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from PIL import Image

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.plugins.transforms import local_exiftool
from omni_bi.services import build_services
from omni_bi.store.sqlite_store import SQLiteStore
from tests.helpers import Route, fake_fetcher, html_page
from tests.integration.conftest import runs_of

NEWS = "https://news.example.com/clinic-service"
BLOCKED = "https://news.example.com/medical-group-bulletin"
NPI = "1234567893"
LESSON = "Verify registry discrepancies before exporting a recommendation."
QUESTION = "Compare clinic referral volumes and registry evidence."


def routes() -> dict[str, Route]:
    payloads = {
        "https://data.sec.gov/submissions/CIK0000000123.json": {
            "cik": 123,
            "name": "Valley Hospital Services",
            "sic": "8062",
        },
        "https://npiregistry.cms.hhs.gov/api/?"
        + urlencode(
            {
                "version": "2.1",
                "number": NPI,
                "limit": 1,
            }
        ): {
            "results": [
                {
                    "number": NPI,
                    "enumeration_type": "NPI-1",
                    "basic": {"first_name": "Mock", "last_name": "Provider", "credential": "MD"},
                    "addresses": [
                        {"address_purpose": "LOCATION", "city": "Riverton", "state": "NY"}
                    ],
                }
            ],
        },
        "https://data.cms.gov/provider-data/api/1/datastore/query/mj5m-pzi6/0?"
        + urlencode(
            {
                "conditions[0][property]": "npi",
                "conditions[0][value]": NPI,
                "conditions[0][operator]": "=",
                "limit": 10,
            }
        ): {
            "results": [
                {
                    "npi": NPI,
                    "pri_spec": "Family Practice",
                    "org_pac_id": "1234567890",
                    "facility_name": "Valley Hospital Services",
                }
            ],
        },
    }
    return {
        **{
            url: (200, {"content-type": "application/json"}, json.dumps(body).encode())
            for url, body in payloads.items()
        },
        NEWS: (
            200,
            {"content-type": "text/html"},
            html_page(
                "Valley hospital adds Saturday appointments",
                "Valley Hospital Services opened weekend clinic appointments to reduce referral "
                "delays. The county referral board will review attendance next quarter. The "
                "program schedules existing staff across two outpatient locations.",
            ),
        ),
        BLOCKED: (402, {"content-type": "text/html"}, b"<title>Paid hospital bulletin</title>"),
    }


@pytest.fixture
async def release_client(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, MockLLMClient]]:
    settings.omni_contact_user_agent = "Vernier release fixtures fixtures@example.invalid"
    settings.default_max_steps = 12

    def exif(executable: str, raw: bytes) -> dict[str, str | int | float]:
        assert executable == "/fixture/exiftool"
        with Image.open(BytesIO(raw)) as image:
            return {"EXIF:Model": image.getexif()[272], "File:ImageWidth": image.width}

    monkeypatch.setattr(
        local_exiftool.shutil,
        "which",
        lambda name: "/fixture/exiftool" if name == "exiftool" else None,
    )
    monkeypatch.setattr(local_exiftool, "_read_metadata", exif)
    fixture_routes = routes()
    fetcher = fake_fetcher(
        fixture_routes,
        dns={httpx.URL(url).host: "93.184.216.36" for url in fixture_routes},
    )
    services = await build_services(settings, fetcher=fetcher)
    bad = "SELECT SUM(CAST(referrals AS INTEGER)) AS referrals FROM clinic_referrals"
    llm = MockLLMClient(
        [
            MockTurn(tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": bad}}]),
            MockTurn(
                tool_calls=[
                    {"name": "duckdb_sql", "arguments": {"sql": bad.replace("CAST(", "TRY_CAST(")}}
                ]
            ),
            MockTurn(
                tool_calls=[
                    {"name": "doc_search", "arguments": {"query": "hospital clinic referrals"}}
                ]
            ),
            MockTurn(tool_calls=[{"name": "list_sources", "arguments": {}}]),
            MockTurn(
                tool_calls=[
                    {
                        "name": "record_decision",
                        "arguments": {
                            "title": "Verify Valley clinic records",
                            "recommendation": "Verify before expanding.",
                            "rationale": "One referral total is unknown.",
                            "confidence": "medium",
                            "evidence_ids": ["{{ds:clinic_referrals}}"],
                        },
                    }
                ]
            ),
            MockTurn(
                tool_calls=[{"name": "export_report", "arguments": {"decision_id": "{{dec:last}}"}}]
            ),
            MockTurn(content="The decision is recorded. No report was exported."),
            MockTurn(content="Repeated the investigation in the current project."),
            MockTurn(content="Reviewed the evidence again after rollback."),
        ],
        embedding_dim=settings.embedding_dim,
    )
    services.llm = llm
    app = create_app(services=services)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            client.app = app  # type: ignore[attr-defined]
            yield client, llm
    finally:
        await services.close()


async def test_v03_project_evidence_and_learning_survive_reopening(
    release_client: tuple[httpx.AsyncClient, MockLLMClient],
    settings: Settings,
) -> None:
    client, llm = release_client

    async def post(
        path: str,
        status: int = 201,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> httpx.Response:
        response = await client.post(path, params=params, json=json, data=data, files=files)
        assert response.status_code == status, response.text
        return response

    project = (await post("/v1/projects", json={})).json()
    assert project["name"] == "Untitled Project"
    project_id = project["id"]
    path, scope = f"/v1/projects/{project_id}", {"project_id": project_id}
    uploaded = await post(
        "/v1/ingest/upload",
        200,
        data=scope,
        files={
            "file": (
                "clinic_referrals.csv",
                b"clinic,referrals\nValley,12\nCounty,unknown\n",
                "text/csv",
            ),
        },
    )
    [dataset] = uploaded.json()["datasets"]
    assert (await client.get(path)).json()["name"] == "Clinic Referrals Research"

    async def acquire(url: str) -> httpx.Response:
        return await post(
            "/v1/ingest", 200, json={**scope, "plugin": "web_url", "params": {"url": url}}
        )

    assert (await acquire(NEWS)).json()["documents"]
    [blocked] = (await acquire(BLOCKED)).json()["blocked_sources"]
    assert blocked["ui_state"] == "paywall"
    image = BytesIO()
    exif = Image.Exif()
    exif[272] = "Offline field camera"
    Image.new("RGB", (40, 20), "white").save(image, format="JPEG", exif=exif)
    clip = (
        await post(
            f"{path}/nodes/{blocked['id']}/manual-clip",
            200,
            files={
                "file": ("bulletin.jpg", image.getvalue(), "image/jpeg"),
            },
        )
    ).json()
    assert clip["source"]["ui_state"] == "normal"
    assert clip["source"]["snapshot_sha256"] == blocked["snapshot_sha256"]
    assert clip["document"]["metadata"]["raw_blob"] == hashlib.sha256(image.getvalue()).hexdigest()
    assert (await client.get(f"{path}/nodes/{blocked['id']}/thumbnail")).status_code == 200
    assert (
        await client.get(f"/v1/projects/prj_default/nodes/{blocked['id']}/thumbnail")
    ).status_code == 404

    async def entity(kind: str, name: str, **extra: object) -> str:
        response = await post(
            f"{path}/entities",
            json={
                "schema_type": kind,
                "primary_name": name,
                "country": "US",
                **extra,
            },
        )
        return response.json()["id"]

    provider = await entity("Person", "Mock Provider", identifiers={"npi": NPI})
    hospital = await entity("Organization", "Valley Hospital Services", identifiers={"cik": "123"})
    alias = await entity("Organization", "Valley Hospital Service Group")
    await client.put("/v1/workspace/settings", json={"web_search_enabled": True})
    for seed, plugin in (
        (provider, "healthcare_npi_cms"),
        (hospital, "sec_edgar"),
        (blocked["id"], "local_exiftool"),
    ):
        job = (
            await post(
                f"{path}/transforms/run",
                202,
                json={
                    "entity_id": seed,
                    "plugin_name": plugin,
                },
            )
        ).json()
        stream = await client.get(f"{path}/transforms/{job['id']}/stream")
        assert "event: transform_completed" in stream.text
        result = (await client.get(f"{path}/transforms/{job['id']}")).json()["result"]
        assert result["raw_snapshots"] and result["statements"]
        assert all(statement["snapshot_sha256"] for statement in result["statements"])
    assert any(
        item["value"] == "Offline field camera"
        for item in (await client.get(f"{path}/entities/{blocked['id']}/statements")).json()
    )
    for seed, address in ((hospital, "14 Valley Drive"), (alias, "22 River Road")):
        await post(f"{path}/entities/{seed}/statements", json={"prop": "address", "value": address})
    await post(
        "/v1/entities/judgements",
        200,
        params=scope,
        json={
            "entity_a": hospital,
            "entity_b": alias,
            "decision": "POSITIVE",
        },
    )
    conflicts = (await client.get(f"{path}/entities/{hospital}/contradictions")).json()
    assert {item["value"] for item in conflicts} == {"14 Valley Drive", "22 River Road"}

    thread = (await post("/v1/threads", json={"title": "Clinic investigation", **scope})).json()[
        "id"
    ]
    run_url = f"/v1/threads/{thread}/runs"
    first = (await post(run_url, 202, json={"prompt": QUESTION}, params=scope)).json()["id"]
    manager = runs_of(client)
    await manager.wait(first)
    [approval] = (await client.get(f"/v1/runs/{first}/approvals", params=scope)).json()
    rejected = (
        await post(
            f"/v1/approvals/{approval['id']}/decide",
            200,
            params=scope,
            json={
                "decision": "rejected",
                "note": LESSON,
            },
        )
    ).json()
    assert rejected["execution_status"] == "not_started"
    await manager.wait(first)
    assert (await client.get(f"/v1/runs/{first}", params=scope)).json()["status"] == "completed"
    [decision] = (await client.get("/v1/decisions", params=scope)).json()
    assert dataset["id"] in decision["evidence_ids"]
    await post(f"/v1/runs/{first}/endorse", params=scope, json={"name": "clinic_referral_review"})
    await manager.reflector.drain()
    adaptations = (await client.get(f"{path}/adaptations")).json()
    sql = next(item for item in adaptations if item["kind"] == "sql_pattern")
    rule = next(item for item in adaptations if item["kind"] == "judgment_rule")
    assert sql["status"] == "active" and sql["evidence_run_ids"] == [first]
    assert rule["status"] == "pending_approval" and rule["after_json"]["rule_text"] == LESSON
    [playbook] = (await client.get(f"{path}/playbooks")).json()
    assert playbook["status"] == "draft" and playbook["source_run_id"] == first
    await post(f"/v1/adaptations/{rule['id']}/approve", 200, params=scope, json={})
    await post(f"/v1/playbooks/{playbook['id']}/activate", 200, params=scope)
    replay = (
        await post(f"/v1/playbooks/{playbook['id']}/run", params=scope, json={"thread_id": thread})
    ).json()
    await manager.wait(replay["id"])
    system = llm.calls[-1][0][0]["content"]
    assert "TRY_CAST(column AS target_type)" in system and LESSON in system
    assert "clinic_referral_review [endorsed_query]" in system
    assert (
        "Suggested tool order: duckdb_sql, doc_search, list_sources, record_decision"
        in llm.calls[-1][0][-1]["content"]
    )
    await post(f"/v1/adaptations/{rule['id']}/rollback", 200, params=scope)
    third = (await post(run_url, 202, json={"prompt": QUESTION}, params=scope)).json()["id"]
    await manager.wait(third)
    assert LESSON not in llm.calls[-1][0][0]["content"]
    assert not list(settings.export_dir.glob("*.md"))

    reopened = SQLiteStore(settings.sqlite_path, embedding_dim=settings.embedding_dim)
    try:
        assert (await reopened.list_playbooks(project_id))[0].times_used == 1
        assert [item.id for item in await reopened.list_adaptations(project_id, "rolled_back")] == [
            rule["id"]
        ]
        assert len(await reopened.list_source_telemetry(project_id)) >= 3
        view = await reopened.read_canvas(project_id)
        assert hospital in view.contested_entity_ids and alias in view.contested_entity_ids
        saved = await reopened.get_blocked_source(project_id, blocked["id"])
        assert saved is not None and saved.resolved_document_id == clip["document"]["id"]
    finally:
        await reopened.close()
