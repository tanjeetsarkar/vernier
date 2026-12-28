"""Phase 3 tests: checkpoint crash-resume, frozen prefix parity, budgets, reissue, cancel, DLQ."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, cast

import httpx
import jwt
import pytest
from alembic.config import Config
from pydantic import SecretStr

from alembic import command
from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.harness.runner import RunManager
from omni_bi.models import Run, new_id, utcnow
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from omni_bi.store.redis_setup import STREAM_DLQ, STREAM_LEARNING_COMPLETED
from vernier_contracts.jobs import CheckpointState, RunBudget, RunJob
from vernier_contracts.principal import INTERNAL_JWT_AUDIENCE, INTERNAL_JWT_ISSUER
from vernier_harness.config import HarnessSettings
from vernier_harness.context import prefix_sha256
from vernier_harness.llm import MockHarnessLLM, MockTurn
from vernier_harness.orchestrator import (
    GROUP_HARNESS_WORKERS,
    STREAM_HARNESS_RUN,
    HarnessOrchestrator,
    ensure_harness_stream,
)
from vernier_harness.pg_store import HarnessPgStore

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
JWT_SECRET = "j" * 48
SVC_TOKEN = "svc-" + "t" * 36


class _SimulatedPodCrash(BaseException):
    pass


def _decode_str(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _first_stream_entry(resp: Any) -> tuple[str, dict[str, str]]:
    assert resp
    eid_raw, fields_raw = cast(tuple[bytes | str, dict[bytes | str, bytes | str]], resp[0][1][0])
    return _decode_str(eid_raw), {
        _decode_str(k): _decode_str(v) for k, v in fields_raw.items()
    }


async def test_checkpoint_resume_reissue_budget_cancel_and_dlq(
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
    test_db = "vernier_test_harness_resume"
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
        await redis_client.delete(STREAM_HARNESS_RUN, STREAM_LEARNING_COMPLETED, STREAM_DLQ)
        await ensure_harness_stream(redis_client)

        core_settings = Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            omni_data_dir=tmp_path / "core_data",
            store_backend="postgres",
            blob_backend="local",
            bus_backend="redis",
            omni_database_url=target_dsn,
            redis_url=redis_url,
            llm_provider="mock",
            embedding_dim=64,
            internal_jwt_secret=SecretStr(JWT_SECRET),
            internal_service_token=SecretStr(SVC_TOKEN),
            harness_mode="remote",
        )
        svc = await build_services(core_settings, llm=MockLLMClient())
        app = create_app(core_settings, services=svc)
        app.state.services = svc
        pg = await HarnessPgStore.create(target_dsn)
        try:
            ing = await svc.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
            ds = ing.datasets[0]
            thr = await svc.store.create_thread("crash resume")
            manager = RunManager(svc)

            # 1) Crash after step 4 checkpoint (2 THINK + 2 ACT = step_index 4) -> pod-b resumes.
            run = await manager.start(
                thr.id, "Count sales rows", project_id="prj_default", user_id="alice"
            )
            entries = await redis_client.xreadgroup(
                GROUP_HARNESS_WORKERS, "pod-a", {STREAM_HARNESS_RUN: ">"}, count=1
            )
            eid, fields = _first_stream_entry(entries)

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://vernier-core:8000"
            ) as http_client:
                h_cfg_a = HarnessSettings(
                    _env_file=None,  # pyright: ignore[reportCallIssue]
                    omni_database_url=target_dsn,
                    redis_url=redis_url,
                    core_internal_url="http://vernier-core:8000",
                    internal_service_token=SecretStr(SVC_TOKEN),
                    pod_name="pod-a",
                )

                def _crash_at_step_4(cp: CheckpointState) -> None:
                    if cp.step_index == 4:
                        raise _SimulatedPodCrash("pod killed after step 4")

                llm_a = MockHarnessLLM(
                    [
                        MockTurn(tool_calls=[{"name": "list_sources", "arguments": {}}]),
                        MockTurn(
                            tool_calls=[
                                {
                                    "name": "duckdb_sql",
                                    "arguments": {"sql": f"SELECT COUNT(*) AS n FROM {ds.name}"},
                                }
                            ]
                        ),
                    ]
                )
                orch_a = HarnessOrchestrator(
                    settings=h_cfg_a,
                    pg=pg,
                    redis_client=redis_client,
                    llm=llm_a,
                    http_client=http_client,
                    on_after_checkpoint=_crash_at_step_4,
                )
                with pytest.raises(_SimulatedPodCrash):
                    await orch_a.process_entry(eid, fields)

                cp4 = await pg.load_latest_checkpoint(run.id)
                assert cp4 is not None and cp4.step_index == 4
                saved_prefix_hash = cp4.frozen_memory_json["_prefix_sha256"]

                # Second pod reclaims via XAUTOCLAIM after idle window & resumes with identical prefix.
                await asyncio.sleep(0.05)
                h_cfg_b = h_cfg_a.model_copy(update={"pod_name": "pod-b"})
                llm_b = MockHarnessLLM(
                    [MockTurn(content=f"Analysis complete backed by {ds.id}.")]
                )
                orch_b = HarnessOrchestrator(
                    settings=h_cfg_b, pg=pg, redis_client=redis_client, llm=llm_b, http_client=http_client
                )
                outcomes = await orch_b.reap_once(min_idle_ms=10)
                assert outcomes == ["completed"]
                assert prefix_sha256(llm_b.seen_messages[0][0]["content"]) == saved_prefix_hash

                done = await svc.store.get_run(run.id)
                assert done is not None and done.status == "completed"
                assert ds.id in (done.final_answer or "")
                # Mandatory view fallback executed on commit!
                views = await svc.store.list_views(run.id)
                assert len(views) >= 1
                # Learning stream received completed run
                learn_entries = cast(
                    list[tuple[bytes | str, dict[bytes | str, bytes | str]]],
                    await redis_client.xrange(STREAM_LEARNING_COMPLETED),
                )
                assert any(
                    _decode_str(r[1][b"run_id"]) == run.id for r in learn_entries
                )

                # 2) Expired JWT triggers /internal/v1/auth/reissue + security negative checks.
                run2 = Run(
                    id=new_id("run"),
                    thread_id=thr.id,
                    project_id="prj_default",
                    prompt="Reissue check",
                    status="running",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                await svc.store.create_run(run2)
                now = int(time.time())
                expired_tok = jwt.encode(
                    {
                        "sub": "alice",
                        "role": "analyst",
                        "project_id": "prj_default",
                        "run_id": run2.id,
                        "capabilities": ["intelligence:read", "research:run"],
                        "iss": INTERNAL_JWT_ISSUER,
                        "aud": INTERNAL_JWT_AUDIENCE,
                        "iat": now - 1800,
                        "exp": now - 60,
                    },
                    JWT_SECRET,
                    algorithm="HS256",
                )
                very_old_tok = jwt.encode(
                    {
                        "sub": "alice",
                        "role": "analyst",
                        "project_id": "prj_default",
                        "run_id": run2.id,
                        "capabilities": ["intelligence:read", "research:run"],
                        "iss": INTERNAL_JWT_ISSUER,
                        "aud": INTERNAL_JWT_AUDIENCE,
                        "iat": now - 100_000,
                        "exp": now - 90_000,
                    },
                    JWT_SECRET,
                    algorithm="HS256",
                )
                # Wrong service token -> 401; >24h old -> 401; completed run -> 409
                assert (
                    await http_client.post(
                        "/internal/v1/auth/reissue",
                        headers={"X-Vernier-Service-Auth": "bad"},
                        json={"run_id": run2.id, "expired_token": expired_tok},
                    )
                ).status_code == 401
                assert (
                    await http_client.post(
                        "/internal/v1/auth/reissue",
                        headers={"X-Vernier-Service-Auth": SVC_TOKEN},
                        json={"run_id": run2.id, "expired_token": very_old_tok},
                    )
                ).status_code == 401
                valid_completed_tok = sign_principal_token(
                    AuthPrincipal(subject="alice", role="analyst"),
                    core_settings,
                    project_id="prj_default",
                    run_id=run.id,
                )
                assert (
                    await http_client.post(
                        "/internal/v1/auth/reissue",
                        headers={"X-Vernier-Service-Auth": SVC_TOKEN},
                        json={"run_id": run.id, "expired_token": valid_completed_tok},
                    )
                ).status_code == 409

                # Valid expired token on active run reissues & completes cleanly
                job2 = RunJob(
                    run_id=run2.id,
                    thread_id=thr.id,
                    project_id="prj_default",
                    user_id="alice",
                    prompt="Reissue check",
                    principal_token=expired_tok,
                    idempotency_key=f"run:{run2.id}:init",
                )
                e2 = _decode_str(
                    await redis_client.xadd(STREAM_HARNESS_RUN, {"job": job2.model_dump_json()})
                )
                await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-b", {STREAM_HARNESS_RUN: ">"}, count=10
                )
                llm_reissue = MockHarnessLLM([MockTurn(content="Reissued and completed.")])
                orch_r = HarnessOrchestrator(
                    settings=h_cfg_b,
                    pg=pg,
                    redis_client=redis_client,
                    llm=llm_reissue,
                    http_client=http_client,
                )
                assert await orch_r.process_entry(e2, {"job": job2.model_dump_json()}) == "completed"

                # 3) max_steps budget enforced
                run3 = await manager.start(
                    thr.id, "Runaway loop", project_id="prj_default", user_id="alice"
                )
                e3_resp = await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-b", {STREAM_HARNESS_RUN: ">"}, count=10
                )
                e3_id, e3_fields = _first_stream_entry(e3_resp)
                e3_job = json.loads(e3_fields["job"])
                e3_job["budget"] = RunBudget(max_steps=2, max_tool_calls=10).model_dump()
                e3_fields["job"] = json.dumps(e3_job)
                looping_llm = MockHarnessLLM(
                    [MockTurn(tool_calls=[{"name": "list_sources", "arguments": {}}])] * 5
                )
                orch_b3 = HarnessOrchestrator(
                    settings=h_cfg_b,
                    pg=pg,
                    redis_client=redis_client,
                    llm=looping_llm,
                    http_client=http_client,
                )
                assert await orch_b3.process_entry(e3_id, e3_fields) == "failed"
                r3 = await svc.store.get_run(run3.id)
                assert r3 is not None and r3.status == "failed" and "max_steps" in (r3.error or "")

                # 4) Cancel stops run without overwriting status
                run4 = await manager.start(
                    thr.id, "Cancel me", project_id="prj_default", user_id="alice"
                )
                await manager.cancel(run4.id)
                e4_resp = await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-b", {STREAM_HARNESS_RUN: ">"}, count=10
                )
                e4_id, e4_fields = _first_stream_entry(e4_resp)
                assert await orch_b.process_entry(e4_id, e4_fields) == "cancelled"
                r4 = await svc.store.get_run(run4.id)
                assert r4 is not None and r4.status == "cancelled"

                # 5) Exceeding max deliveries moves entry to DLQ
                run5 = await manager.start(
                    thr.id, "Poison pill", project_id="prj_default", user_id="alice"
                )
                e5_resp = await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-b", {STREAM_HARNESS_RUN: ">"}, count=10
                )
                e5_id, e5_fields = _first_stream_entry(e5_resp)
                orch_dlq = HarnessOrchestrator(
                    settings=h_cfg_b.model_copy(update={"redis_max_deliveries": 0}),
                    pg=pg,
                    redis_client=redis_client,
                    llm=MockHarnessLLM(),
                    http_client=http_client,
                )
                assert await orch_dlq.process_entry(e5_id, e5_fields) == "dlq"
                r5 = await svc.store.get_run(run5.id)
                assert r5 is not None and r5.status == "failed"
                dlq_entries = cast(list[Any], await redis_client.xrange(STREAM_DLQ))
                assert len(dlq_entries) == 1
        finally:
            await pg.close()
            await svc.close()
            await redis_client.delete(STREAM_HARNESS_RUN, STREAM_LEARNING_COMPLETED, STREAM_DLQ)
            await redis_client.aclose()
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
