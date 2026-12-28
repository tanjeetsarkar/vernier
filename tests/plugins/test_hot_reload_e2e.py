"""Phase 4 E2E test: runtime hot-reload across 2 Harness pods + run bundle pinning + Sandbox."""

from __future__ import annotations

import asyncio
import io
import json
import os
import time
import zipfile
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from pydantic import SecretStr

from alembic import command
from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.security.auth import SESSION_COOKIE, AuthPrincipal, sign_cookie_payload
from omni_bi.services import build_services
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from omni_bi.store.redis_setup import CHANNEL_PLUGINS_RELOADED, STREAM_HARNESS_RUN
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import MockHarnessLLM, MockTurn
from vernier_harness.orchestrator import HarnessOrchestrator
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.skills_runtime import SandboxClient
from vernier_harness.tools import CoreRpcClient
from vernier_sandbox.server import create_sandbox_app

ROOT = Path(__file__).resolve().parents[2]
JWT_SECRET = "r" * 48
SVC_TOKEN = "svc-" + "r" * 36


def _plugin_zip(version: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            ".claude-plugin/plugin.json",
            json.dumps(
                {
                    "name": "live-calc",
                    "version": version,
                    "description": "Returns bundle version from sandbox.",
                }
            ),
        )
        zf.writestr(
            "skills/calc/SKILL.md",
            (
                "---\n"
                "name: calc\n"
                "description: Compute value in sandbox.\n"
                "---\n"
                f"Run scripts/calc.py (version {version}).\n"
            ),
        )
        info = zipfile.ZipInfo("skills/calc/scripts/calc.py")
        info.external_attr = 0o100755 << 16
        zf.writestr(info, f"print('LIVE_CALC_VERSION={version}')\n".encode())
    return buf.getvalue()


async def test_hot_reload_across_two_pods_and_run_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    redis_url = os.environ.get("OMNI_TEST_REDIS_URL")
    if not pg_url or not redis_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL and OMNI_TEST_REDIS_URL required")

    import asyncpg
    import redis.asyncio as aioredis

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_phase4_hot_reload"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    try:
        target_dsn = f"{base_dsn}/{test_db}"
        monkeypatch.setenv("OMNI_DATABASE_URL", target_dsn)
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        await asyncio.to_thread(command.upgrade, cfg, "head")

        redis_client = aioredis.from_url(redis_url)
        await redis_client.delete(STREAM_HARNESS_RUN)

        core_settings = Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            omni_data_dir=tmp_path / "core_data",
            store_backend="postgres",
            blob_backend="local",
            bus_backend="redis",
            omni_database_url=target_dsn,
            redis_url=redis_url,
            omni_auth_required=True,
            omni_bi_auth_mode="local",
            omni_session_secret=SecretStr("s" * 40),
            internal_jwt_secret=SecretStr(JWT_SECRET),
            internal_service_token=SecretStr(SVC_TOKEN),
            harness_mode="inprocess",
            llm_provider="mock",
            embedding_dim=64,
        )
        svc = await build_services(core_settings, llm=MockLLMClient())
        core_app = create_app(core_settings, services=svc)
        core_app.state.services = svc
        sbx_app = create_sandbox_app(
            plugins_dir=tmp_path / "sbx_plugins",
            workspace_dir=tmp_path / "sbx_ws",
            max_memory_mb=0,
        )
        pg = await HarnessPgStore.create(target_dsn)
        try:
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=core_app), base_url="http://vernier-core:8000"
                ) as core_http,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=sbx_app), base_url="http://vernier-sandbox:8090"
                ) as sbx_http,
            ):
                sbx_client = SandboxClient(
                    base_url="http://vernier-sandbox:8090", http_client=sbx_http
                )
                h_cfg_a = HarnessSettings(
                    _env_file=None,  # pyright: ignore[reportCallIssue]
                    omni_database_url=target_dsn,
                    redis_url=redis_url,
                    plugin_cache_dir=tmp_path / "h_cache_a",
                    pod_name="pod-a",
                )
                h_cfg_b = h_cfg_a.model_copy(
                    update={"plugin_cache_dir": tmp_path / "h_cache_b", "pod_name": "pod-b"}
                )
                orch_a = HarnessOrchestrator(
                    settings=h_cfg_a,
                    pg=pg,
                    redis_client=redis_client,
                    llm=MockHarnessLLM([MockTurn(content="ok")]),
                    http_client=core_http,
                    sandbox=sbx_client,
                )
                orch_b = HarnessOrchestrator(
                    settings=h_cfg_b,
                    pg=pg,
                    redis_client=redis_client,
                    llm=MockHarnessLLM([MockTurn(content="ok")]),
                    http_client=core_http,
                    sandbox=sbx_client,
                )

                # Warm both caches with empty catalog
                assert await orch_a.skill_cache.get_active_skills("prj_default") == []
                assert await orch_b.skill_cache.get_active_skills("prj_default") == []

                # Start Pub/Sub reload listeners on both pods (no restart!)
                task_a = asyncio.create_task(orch_a._plugin_reload_loop())
                task_b = asyncio.create_task(orch_b._plugin_reload_loop())
                await asyncio.sleep(0.15)
                try:
                    admin_cookie = sign_cookie_payload(
                        {"sub": "root", "role": "admin"}, core_settings
                    )
                    # Install & approve v1
                    r1 = await core_http.post(
                        "/v1/plugins/install",
                        cookies={SESSION_COOKIE: admin_cookie},
                        files={"file": ("live-calc-1.zip", _plugin_zip("1.0.0"), "application/zip")},
                    )
                    assert r1.status_code == 201, r1.text
                    sha_v1 = r1.json()["plugin"]["active_sha256"]
                    assert (
                        await core_http.post(
                            "/v1/plugins/live-calc/approve", cookies={SESSION_COOKIE: admin_cookie}
                        )
                    ).status_code == 200

                    # Both pods hot-reload in < 2s!
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        sa = await orch_a.skill_cache.get_active_skills("prj_default")
                        sb = await orch_b.skill_cache.get_active_skills("prj_default")
                        if sa and sb and sa[0].bundle_sha256 == sha_v1 and sb[0].bundle_sha256 == sha_v1:
                            break
                        await asyncio.sleep(0.05)
                    assert (await orch_a.skill_cache.get_active_skills("prj_default"))[0].bundle_sha256 == sha_v1
                    assert (await orch_b.skill_cache.get_active_skills("prj_default"))[0].bundle_sha256 == sha_v1

                    # Pin Run A to v1
                    pins_run_a = {"live-calc": sha_v1}

                    # Upgrade to v2 and publish reload
                    r2 = await core_http.post(
                        "/v1/plugins/install",
                        cookies={SESSION_COOKIE: admin_cookie},
                        files={"file": ("live-calc-2.zip", _plugin_zip("2.0.0"), "application/zip")},
                    )
                    assert r2.status_code == 201
                    sha_v2 = r2.json()["plugin"]["active_sha256"]
                    assert (
                        await core_http.post(
                            "/v1/plugins/live-calc/approve", cookies={SESSION_COOKIE: admin_cookie}
                        )
                    ).status_code == 200
                    assert CHANNEL_PLUGINS_RELOADED == "vernier:control:plugins:reloaded"

                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        sa = await orch_a.skill_cache.get_active_skills("prj_default")
                        if sa and sa[0].bundle_sha256 == sha_v2:
                            break
                        await asyncio.sleep(0.05)
                    assert (await orch_a.skill_cache.get_active_skills("prj_default"))[0].bundle_sha256 == sha_v2

                    # Run A (pinned to v1) still runs v1; Run B runs v2!
                    from omni_bi.security.principal_jwt import sign_principal_token

                    tok = sign_principal_token(
                        AuthPrincipal(subject="alice", role="analyst"),
                        core_settings,
                        project_id="prj_default",
                    )
                    rpc = CoreRpcClient(
                        base_url="http://vernier-core:8000",
                        principal_token=tok,
                        run_id="run_pin_test",
                        service_token=SVC_TOKEN,
                        http_client=core_http,
                    )
                    out_a = await orch_a.skill_cache.run_skill_script(
                        "live-calc:calc",
                        "scripts/calc.py",
                        [],
                        project_id="prj_default",
                        bundle_pins=pins_run_a,
                        run_id="run_a",
                        rpc=rpc,
                    )
                    out_b = await orch_b.skill_cache.run_skill_script(
                        "live-calc:calc",
                        "scripts/calc.py",
                        [],
                        project_id="prj_default",
                        bundle_pins={"live-calc": sha_v2},
                        run_id="run_b",
                        rpc=rpc,
                    )
                    assert out_a["ok"] is True and "LIVE_CALC_VERSION=1.0.0" in out_a["stdout"]
                    assert out_b["ok"] is True and "LIVE_CALC_VERSION=2.0.0" in out_b["stdout"]
                finally:
                    orch_a.request_stop()
                    orch_b.request_stop()
                    task_a.cancel()
                    task_b.cancel()
                    await asyncio.gather(task_a, task_b, return_exceptions=True)
        finally:
            await pg.close()
            await svc.close()
            await redis_client.delete(STREAM_HARNESS_RUN)
            await redis_client.aclose()
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
