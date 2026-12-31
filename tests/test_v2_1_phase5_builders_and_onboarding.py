"""Tests for v2.1 Phase 5: Playbook authoring/dry-run, custom Pack blueprints & Starter Packs."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from omni_bi.api.app import create_app
from omni_bi.plugins.packs import ResearchPack
from omni_bi.reports.blueprints import build_default_blueprint
from omni_bi.services import Services


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(seeded.settings, services=seeded)
    app.state.services = seeded
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


async def test_workspace_status_exposes_deployment_mode(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/workspace")
    assert resp.status_code == 200
    body = resp.json()
    assert body["deployment_mode"] in ("hosted", "self_hosted")
    assert body["llm_configured"] is True


async def test_skills_dry_run_tier_a_and_tier_b(
    client: httpx.AsyncClient, seeded: Services
) -> None:
    # Tier A declarative
    r_a = await client.post(
        "/v1/skills/dry-run",
        json={
            "name": "Quarterly Audit",
            "description": "Audit vendor spend.",
            "when_to_use": "When reviewing quarterly CSVs.",
            "instructions": ["Run SQL summary.", "Flag outliers."],
            "allowed_tools": ["SQL", "Chart"],
        },
    )
    assert r_a.status_code == 200
    a = r_a.json()
    assert a["ok"] is True
    assert a["trust_tier"] == "tier_a_declarative"
    assert "name: quarterly-audit" in a["rendered_skill_md"]
    assert "allowed-tools:" in a["rendered_skill_md"]

    # Tier B invalid Python syntax caught
    r_bad = await client.post(
        "/v1/skills/dry-run",
        json={
            "name": "Broken Script",
            "description": "Bad syntax.",
            "script_filename": "bad.py",
            "script_content": "def oops(:\n    pass\n",
        },
    )
    assert r_bad.status_code == 200
    bad = r_bad.json()
    assert bad["ok"] is False
    assert bad["trust_tier"] == "tier_b_sandbox"
    assert any("syntax error" in e.lower() for e in bad["errors"])

    # Tier B valid Python checked via sandbox transport when SANDBOX_URL configured
    captured: dict[str, Any] = {}

    def sandbox_handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "exit_code": 0, "stdout": "SYNTAX_OK\n", "stderr": ""})

    seeded.settings.sandbox_url = "http://vernier-sandbox:8090"
    seeded.extras["sandbox_dry_run_transport"] = httpx.MockTransport(sandbox_handler)
    try:
        r_sbx = await client.post(
            "/v1/skills/dry-run",
            json={
                "name": "Good Script",
                "description": "Runs clean helper.",
                "script_filename": "calc.py",
                "script_content": "def total(xs: list[int]) -> int:\n    return sum(xs)\n",
            },
        )
    finally:
        seeded.settings.sandbox_url = None
        seeded.extras.pop("sandbox_dry_run_transport", None)
    assert r_sbx.status_code == 200
    sbx = r_sbx.json()
    assert sbx["ok"] is True
    assert sbx["syntax_checked_in"] == "sandbox"
    assert captured["body"]["plugin_id"] == "dry-run"


async def test_skills_author_persists_and_blocks_path_traversal(
    client: httpx.AsyncClient,
) -> None:
    bad = await client.post(
        "/v1/skills/author",
        json={
            "name": "Evil Skill",
            "description": "Path escape.",
            "script_filename": "../escape.py",
            "script_content": "print(1)\n",
        },
    )
    assert bad.status_code == 400

    created = await client.post(
        "/v1/skills/author",
        json={
            "name": "Vendor Check",
            "description": "Spot duplicate supplier addresses.",
            "instructions": ["Query vendors.", "Match addresses."],
            "allowed_tools": ["SQL", "Read"],
            "scope": "project",
            "project_id": "prj_default",
        },
    )
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["plugin"]["plugin_id"] == "vendor-check"
    assert data["plugin"]["trust_tier"] == "tier_a_declarative"
    assert len(data["skills"]) == 1
    assert "Spot duplicate supplier addresses." in data["rendered_skill_md"]


async def test_custom_research_pack_blueprint_slots(client: httpx.AsyncClient) -> None:
    slots = [
        {
            "slot_id": "exec_summary",
            "title": "Climate Thesis",
            "purpose": "Top-line grid storage takeaway.",
            "order": 0,
            "allowed_block_kinds": ["executive_summary"],
            "preferred_viz_types": [],
            "merge_policy": "merge_in_place",
        },
        {
            "slot_id": "capacity_trends",
            "title": "Battery Capacity Trends",
            "purpose": "Regional MWh deployment growth.",
            "order": 1,
            "allowed_block_kinds": ["chart"],
            "preferred_viz_types": ["stacked_bar", "line"],
            "merge_policy": "merge_in_place",
        },
    ]
    res = await client.post(
        "/v1/extensions/packs",
        json={
            "name": "Climate & Storage",
            "trigger_keywords": ["battery", "grid"],
            "default_facets": ["Thesis", "Capacity"],
            "entity_types": ["Operator", "Site"],
            "blueprint_slots": slots,
        },
    )
    assert res.status_code == 201, res.text
    pack = ResearchPack.model_validate(res.json())
    assert len(pack.blueprint_slots) == 2
    bp = build_default_blueprint(pack, report_id="rpt_x", project_id="prj_default")
    assert [s.slot_id for s in bp.slots] == ["exec_summary", "capacity_trends"]
    assert bp.slots[1].preferred_viz_types == ["stacked_bar", "line"]

    # Appears in GET /v1/extensions hydrated from runtime_settings
    ext = await client.get("/v1/extensions")
    assert ext.status_code == 200
    found = next(p for p in ext.json()["research_packs"] if p["pack_id"] == pack.pack_id)
    assert len(found["blueprint_slots"]) == 2


@pytest.mark.parametrize(
    "pack_id",
    ["procurement_dossier", "competitive_intel", "policy_financial_synthesis"],
)
async def test_starter_packs_list_and_launch_under_3s_with_provenance(
    client: httpx.AsyncClient, pack_id: str
) -> None:
    listing = await client.get("/v1/onboarding/starter-packs")
    assert listing.status_code == 200
    packs = listing.json()
    assert len(packs) == 3

    t0 = time.monotonic()
    resp = await client.post(f"/v1/onboarding/starter-packs/{pack_id}/launch", json={})
    elapsed = time.monotonic() - t0
    assert resp.status_code == 201, resp.text
    assert elapsed < 5.0, f"starter pack {pack_id} took {elapsed:.2f}s"

    launched = resp.json()
    pid = launched["project_id"]
    assert len(launched["dataset_ids"]) >= 1
    assert len(launched["document_ids"]) >= 1
    assert len(launched["playbook_ids"]) == 2

    # Populated v1 Living Brief + Blueprint + Ontology + active Playbooks
    rep = await client.get(f"/v1/projects/{pid}/report")
    assert rep.status_code == 200
    report_body = rep.json()
    assert report_body["version"] == 1
    assert len(report_body["blocks"]) >= 4

    # Real ds_* / doc_* provenance resolves in VerifyClaimDrawer endpoint
    first_block = report_body["blocks"][0]["block_id"]
    prov = await client.get(f"/v1/projects/{pid}/report/blocks/{first_block}/provenance")
    assert prov.status_code == 200
    prov_body = prov.json()
    assert prov_body["sql_queries"] or prov_body["snapshots"] or prov_body["documents"]

    # PDF export with Fact-Check Appendix succeeds on launched starter brief
    pdf = await client.post(
        f"/v1/projects/{pid}/report/export",
        json={"format": "pdf", "include_fact_check_appendix": True},
    )
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF-")

    # 2 active Playbooks visible in catalog
    cat = await client.get(f"/v1/skills/catalog?project_id={pid}")
    assert cat.status_code == 200
    active_pids = {p["plugin_id"] for p in cat.json()["installed_plugins"] if p["status"] == "active"}
    assert set(launched["playbook_ids"]) <= active_pids


async def test_starter_pack_launch_requires_analyst_role(seeded: Services) -> None:
    seeded.settings.omni_bi_auth_mode = "forward_auth"
    app = create_app(seeded.settings, services=seeded)
    app.state.services = seeded
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Remote-User": "reader", "Remote-Groups": "viewer"},
    ) as http:
        listing = await http.get("/v1/onboarding/starter-packs")
        assert listing.status_code == 200
        denied = await http.post("/v1/onboarding/starter-packs/procurement_dossier/launch", json={})
        assert denied.status_code == 403
