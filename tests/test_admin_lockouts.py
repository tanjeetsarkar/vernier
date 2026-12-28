"""M14.2 tests: RBAC capabilities, extensions lockouts, local_users auth, and `omni-bi admin` CLI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from omni_bi.api.app import create_app
from omni_bi.cli import app as cli_app
from omni_bi.config import McpServerConfig, Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.security.auth import hash_password
from omni_bi.services import build_services

runner = CliRunner()


async def test_auth_me_capabilities_and_extensions_lockouts(tmp_path: Path) -> None:
    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="forward_auth",
        mcp_enabled=True,
        mcp_servers_json=json.dumps(
            [{"name": "internal_db", "url": "http://10.0.0.9:8080/mcp", "allowed_tools": []}]
        ),
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            app.state.services = services
            viewer = {"Remote-User": "alice", "Remote-Groups": "viewer"}
            analyst = {"Remote-User": "bob", "Remote-Groups": "analyst"}
            approver = {"Remote-User": "carol", "Remote-Groups": "approver"}
            admin = {"Remote-User": "dave", "Remote-Groups": "admin"}

            # /v1/auth/me exposes user_id + capabilities[] alongside legacy subject.
            v_me = (await client.get("/v1/auth/me", headers=viewer)).json()
            assert v_me["user_id"] == "alice" and v_me["subject"] == "alice"
            assert "packs:write" not in v_me["capabilities"]
            assert "audit:read" not in v_me["capabilities"]

            an_me = (await client.get("/v1/auth/me", headers=analyst)).json()
            assert "packs:write" in an_me["capabilities"]
            assert "mcp:test" not in an_me["capabilities"]

            ap_me = (await client.get("/v1/auth/me", headers=approver)).json()
            assert "approvals:decide" in ap_me["capabilities"]
            assert "secrets:manage" not in ap_me["capabilities"]

            ad_me = (await client.get("/v1/auth/me", headers=admin)).json()
            assert {"audit:read", "usage:read_all", "mcp:test", "users:manage"} <= set(
                ad_me["capabilities"]
            )

            # Viewer cannot create/update packs or test MCP servers.
            assert (
                await client.post(
                    "/v1/extensions/packs",
                    headers=viewer,
                    json={"name": "Nope", "default_facets": ["Overview"], "entity_types": ["Subject"]},
                )
            ).status_code == 403
            assert (
                await client.put(
                    "/v1/extensions/packs/general", headers=viewer, json={"enabled": False}
                )
            ).status_code == 403

            # Analyst can create packs (default allow_analyst_custom_packs=true), cannot test MCP.
            created = await client.post(
                "/v1/extensions/packs",
                headers=analyst,
                json={"name": "Retail", "default_facets": ["Pricing"], "entity_types": ["Brand"]},
            )
            assert created.status_code == 201
            assert (
                await client.post(
                    "/v1/extensions/mcp/test",
                    headers=analyst,
                    json={"name": "test", "url": "http://127.0.0.1:9000/mcp"},
                )
            ).status_code == 403

            # GET /v1/extensions masks raw MCP URLs and env hints for non-admins.
            non_admin_ext = (await client.get("/v1/extensions", headers=analyst)).json()
            assert non_admin_ext["mcp_servers"][0]["url"] == ""
            assert all(c["config_hint"] == "" for c in non_admin_ext["connectors"])
            assert all(a["config_hint"] == "" for a in non_admin_ext["actions"])

            admin_ext = (await client.get("/v1/extensions", headers=admin)).json()
            assert admin_ext["mcp_servers"][0]["url"] == "http://10.0.0.9:8080/mcp"

            # Admin MCP test probe logs `mcp.registered` with probe_only=True on success.
            with (
                patch(
                    "omni_bi.api.routes.extensions.McpClient.initialize",
                    new=AsyncMock(return_value=None),
                ),
                patch(
                    "omni_bi.api.routes.extensions.McpClient.list_tools",
                    new=AsyncMock(
                        return_value=[{"name": "ping", "annotations": {"readOnlyHint": True}}]
                    ),
                ),
            ):
                mcp_ok = await client.post(
                    "/v1/extensions/mcp/test",
                    headers=admin,
                    json={"name": "probe_srv", "url": "http://127.0.0.1:9000/mcp"},
                )
            assert mcp_ok.status_code == 200 and mcp_ok.json()["ok"] is True
            audits = await services.store.list_audit_events(action="mcp.registered")
            assert len(audits) == 1
            assert audits[0].details["probe_only"] is True

            # Verify McpServerConfig stays cleanly importable.
            assert (
                McpServerConfig(name="x", url="http://127.0.0.1:8080/mcp", allowed_tools=[]).name
                == "x"
            )

            # Non-admins cannot reach Admin APIs.
            for headers in (viewer, analyst, approver):
                assert (await client.get("/v1/admin/audit", headers=headers)).status_code == 403
                assert (await client.get("/v1/admin/usage", headers=headers)).status_code == 403
                assert (await client.get("/v1/admin/secrets", headers=headers)).status_code == 403
    finally:
        await services.close()


async def test_local_users_login_and_audit(tmp_path: Path) -> None:
    settings = Settings(
        omni_data_dir=tmp_path,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        omni_bi_auth_mode="local",
        omni_session_secret="local-test-secret",  # type: ignore[arg-type]
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        app.state.services = services
        await services.store.create_local_user(
            "analyst@example.com", hash_password("s3cr3t-pass"), "analyst"
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            bad = await client.post(
                "/v1/auth/login",
                json={"username": "analyst@example.com", "password": "wrong"},
            )
            assert bad.status_code == 401

            ok = await client.post(
                "/v1/auth/login",
                json={"username": "analyst@example.com", "password": "s3cr3t-pass"},
            )
            assert ok.status_code == 200
            assert ok.json()["role"] == "analyst"
            assert ok.json()["email"] == "analyst@example.com"

            # Analyst blocked from admin audit.
            assert (await client.get("/v1/admin/audit")).status_code == 403

            failed_events = await services.store.list_audit_events(action="auth.failed")
            login_events = await services.store.list_audit_events(action="auth.login")
            assert len(failed_events) == 1
            assert len(login_events) == 1
    finally:
        await services.close()


def test_cli_admin_commands_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("BLOB_BACKEND", "local")
    monkeypatch.setenv("BUS_BACKEND", "memory")

    # create-user via --password-stdin
    res_create = runner.invoke(
        cli_app,
        ["admin", "create-user", "--email", "bob@example.com", "--role", "analyst", "--password-stdin"],
        input="strong-pass-123\n",
    )
    assert res_create.exit_code == 0, res_create.output
    assert "bob@example.com" in res_create.output

    # set-role
    res_role = runner.invoke(
        cli_app,
        ["admin", "set-role", "--email", "bob@example.com", "--role", "approver"],
    )
    assert res_role.exit_code == 0, res_role.output
    assert "role=approver" in res_role.output

    # set-budget
    res_budget = runner.invoke(
        cli_app,
        ["admin", "set-budget", "--project", "prj_default", "--tokens", "500000"],
    )
    assert res_budget.exit_code == 0, res_budget.output
    assert "500,000" in res_budget.output

    # export-audit (JSONL & CSV)
    out_jsonl = tmp_path / "audit.jsonl"
    res_exp = runner.invoke(cli_app, ["admin", "export-audit", "--out", str(out_jsonl)])
    assert res_exp.exit_code == 0, res_exp.output
    rows = [json.loads(line) for line in out_jsonl.read_text(encoding="utf-8").splitlines() if line]
    actions = {row["action"] for row in rows}
    assert {"user.role_changed", "config.updated"} <= actions

    out_csv = tmp_path / "audit.csv"
    res_csv = runner.invoke(
        cli_app, ["admin", "export-audit", "--out", str(out_csv), "--format", "csv"]
    )
    assert res_csv.exit_code == 0, res_csv.output
    assert "event_id,timestamp,actor_id" in out_csv.read_text(encoding="utf-8")

    # Missing user/project return non-zero exit codes.
    assert (
        runner.invoke(
            cli_app, ["admin", "set-role", "--email", "ghost@example.com", "--role", "viewer"]
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(
            cli_app, ["admin", "set-budget", "--project", "prj_missing", "--tokens", "100"]
        ).exit_code
        == 1
    )
