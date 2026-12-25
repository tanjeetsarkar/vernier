"""Tests for v1.1 Extensions & Research Packs API (`GET/PUT/POST /v1/extensions*`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.api.routes import extensions as extensions_route
from omni_bi.services import Services


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c


async def test_extensions_catalog_and_pack_toggle_and_custom_create(
    client: httpx.AsyncClient,
) -> None:
    resp = await client.get("/v1/extensions")
    assert resp.status_code == 200
    data = resp.json()
    assert {"research_packs", "connectors", "mcp_servers", "actions"} <= set(data)
    assert len(data["research_packs"]) == 4
    assert len(data["connectors"]) == 4
    assert len(data["actions"]) == 3
    assert all(a["requires_approval"] is True for a in data["actions"])

    # Toggle built-in pack off and confirm persistence across reads.
    toggled = await client.put("/v1/extensions/packs/pharma_medicine", json={"enabled": False})
    assert toggled.status_code == 200
    assert toggled.json()["enabled"] is False
    catalog_after = (await client.get("/v1/extensions")).json()
    pharma = next(p for p in catalog_after["research_packs"] if p["pack_id"] == "pharma_medicine")
    assert pharma["enabled"] is False

    # Unknown pack returns 404.
    assert (
        await client.put("/v1/extensions/packs/unknown_pack", json={"enabled": False})
    ).status_code == 404

    # Create custom pack (201) and reject duplicate (409).
    payload = {
        "name": "Climate & Energy",
        "description": "Grid storage, emissions, and renewable economics.",
        "trigger_keywords": ["solar", "battery storage"],
        "default_facets": ["Overview", "Grid Metrics", "Competitors", "Pros & Cons"],
        "entity_types": ["Technology", "Organization", "Metric"],
    }
    created = await client.post("/v1/extensions/packs", json=payload)
    assert created.status_code == 201
    custom = created.json()
    assert custom["pack_id"] == "climate_energy"
    assert custom["is_builtin"] is False
    assert "Subject" in custom["entity_types"]

    dup = await client.post("/v1/extensions/packs", json=payload)
    assert dup.status_code == 409

    refreshed = (await client.get("/v1/extensions")).json()
    assert any(p["pack_id"] == "climate_energy" for p in refreshed["research_packs"])


async def test_mcp_test_endpoint_validation_and_mocked_discovery(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Non-HTTP scheme rejected.
    bad = await client.post(
        "/v1/extensions/mcp/test",
        json={"name": "local", "url": "file:///etc/passwd"},
    )
    assert bad.status_code == 422

    # Mock MCP Streamable HTTP JSON-RPC transport.
    def handler(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content.decode())
        method = msg.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-03-26"}},
            )
        if method == "notifications/initialized":
            return httpx.Response(202, json={})
        if method == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "lookup_company",
                                "description": "Read-only lookup",
                                "annotations": {"readOnlyHint": True},
                            },
                            {
                                "name": "delete_record",
                                "description": "Dangerous mutation",
                                "annotations": {"destructiveHint": True},
                            },
                        ]
                    },
                },
            )
        return httpx.Response(404, json={})

    orig_client = extensions_route.McpClient

    class _PatchedMcpClient(orig_client):
        def __init__(self, server: object) -> None:
            super().__init__(server, transport=httpx.MockTransport(handler))  # type: ignore[arg-type]

    monkeypatch.setattr(extensions_route, "McpClient", _PatchedMcpClient)

    ok = await client.post(
        "/v1/extensions/mcp/test",
        json={"name": "CRM Lookup", "url": "http://127.0.0.1:9999/mcp"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["ok"] is True
    assert body["server"] == "crm_lookup"
    by_name = {t["name"]: t for t in body["tools"]}
    assert by_name["lookup_company"]["read_only"] is True
    assert by_name["lookup_company"]["allowed"] is True
    assert by_name["delete_record"]["read_only"] is False
    assert by_name["delete_record"]["allowed"] is False

    # Unreachable server returns ok=False gracefully (no 500).
    def fail_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    class _FailMcpClient(orig_client):
        def __init__(self, server: object) -> None:
            super().__init__(server, transport=httpx.MockTransport(fail_handler))  # type: ignore[arg-type]

    monkeypatch.setattr(extensions_route, "McpClient", _FailMcpClient)
    err = await client.post(
        "/v1/extensions/mcp/test",
        json={"name": "down", "url": "http://127.0.0.1:9998/mcp"},
    )
    assert err.status_code == 200
    assert err.json()["ok"] is False
    assert "ConnectError" in err.json()["error"]
