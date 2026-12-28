"""Phase 3 tests: `vernier_harness` dependency isolation, tool aliases, and `GET /internal/v1/tools`."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import httpx
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.models import WorkspaceSettings
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from vernier_contracts.principal import PRINCIPAL_HEADER
from vernier_harness.tools import map_tool_alias

TEST_SECRET = "h" * 40


def test_vernier_harness_has_zero_core_or_heavy_imports() -> None:
    code = (
        "import sys; "
        "import vernier_harness, vernier_harness.config, vernier_harness.context, "
        "vernier_harness.memory, vernier_harness.permission, vernier_harness.tools, "
        "vernier_harness.verifier, vernier_harness.loop, vernier_harness.orchestrator, "
        "vernier_harness.app; "
        "banned = [m for m in ('omni_bi', 'duckdb', 'pandera', 'pyarrow') if m in sys.modules]; "
        "assert not banned, f'unexpected imports: {banned}'"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_claude_code_tool_alias_mapper() -> None:
    assert map_tool_alias("WebSearch") == ("web_search", False)
    assert map_tool_alias("WebFetch") == ("web_fetch", False)
    assert map_tool_alias("SQL") == ("duckdb_sql", False)
    assert map_tool_alias("VernierQuery") == ("duckdb_sql", False)
    assert map_tool_alias("duckdb_sql") == ("duckdb_sql", False)
    for name in ("Bash", "Read", "Write", "Edit", "Grep", "Glob"):
        assert map_tool_alias(name) == (name, True)


async def test_internal_tools_discovery_respects_rbac_and_web_policy(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
        internal_jwt_secret=SecretStr(TEST_SECRET),
    )
    svc = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=svc)
    app.state.services = svc
    try:
        viewer_tok = sign_principal_token(
            AuthPrincipal(subject="v", role="viewer"), settings, project_id="prj_default"
        )
        analyst_tok = sign_principal_token(
            AuthPrincipal(subject="a", role="analyst"), settings, project_id="prj_default"
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (
                await client.get(
                    "/internal/v1/tools", headers={PRINCIPAL_HEADER: f"Bearer {viewer_tok}"}
                )
            ).status_code == 403

            # Web disabled by default -> web_fetch omitted
            r_off = await client.get(
                "/internal/v1/tools", headers={PRINCIPAL_HEADER: f"Bearer {analyst_tok}"}
            )
            assert r_off.status_code == 200
            names_off = {t["name"] for t in r_off.json()["tools"]}
            assert {"duckdb_sql", "doc_search", "list_sources", "export_report"} <= names_off
            assert "web_fetch" not in names_off

            # Enable web -> web_fetch offered
            await svc.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
            r_on = await client.get(
                "/internal/v1/tools", headers={PRINCIPAL_HEADER: f"Bearer {analyst_tok}"}
            )
            assert r_on.status_code == 200
            names_on = {t["name"] for t in r_on.json()["tools"]}
            assert "web_fetch" in names_on
    finally:
        await svc.close()
