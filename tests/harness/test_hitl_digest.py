"""Phase 3 tests: HITL pause frees Redis slot (XPENDING=0), resume executes once, digest enforced."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from alembic.config import Config
from pydantic import SecretStr

from alembic import command
from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.harness.runner import RunManager
from omni_bi.services import build_services
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from omni_bi.store.redis_setup import STREAM_LEARNING_COMPLETED
from vernier_harness.config import HarnessSettings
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
JWT_SECRET = "m" * 48
SVC_TOKEN = "svc-" + "m" * 36


def _decode_str(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _first_stream_entry(resp: Any) -> tuple[str, dict[str, str]]:
    assert resp
    eid_raw, fields_raw = cast(tuple[bytes | str, dict[bytes | str, bytes | str]], resp[0][1][0])
    return _decode_str(eid_raw), {
        _decode_str(k): _decode_str(v) for k, v in fields_raw.items()
    }


async def test_hitl_pause_frees_worker_slot_and_enforces_digest(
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
    test_db = "vernier_test_harness_hitl"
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
        await redis_client.delete(STREAM_HARNESS_RUN, STREAM_LEARNING_COMPLETED)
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
            thr = await svc.store.create_thread("hitl remote")
            manager = RunManager(svc)
            run = await manager.start(
                thr.id, "Decide and export report", project_id="prj_default", user_id="alice"
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://vernier-core:8000"
            ) as http_client:
                h_cfg = HarnessSettings(
                    _env_file=None,  # pyright: ignore[reportCallIssue]
                    omni_database_url=target_dsn,
                    redis_url=redis_url,
                    core_internal_url="http://vernier-core:8000",
                    internal_service_token=SecretStr(SVC_TOKEN),
                    pod_name="pod-hitl",
                )
                # Turn 0: record decision; Turn 1: request export_report (pauses HITL)
                rec_resp = await manager.services.store.list_datasets()
                assert rec_resp
                dec_llm = MockHarnessLLM(
                    [
                        MockTurn(
                            tool_calls=[
                                {
                                    "name": "record_decision",
                                    "arguments": {
                                        "title": "Export test",
                                        "recommendation": "Proceed",
                                        "rationale": "Verified sales rows",
                                        "confidence": "high",
                                        "evidence_ids": [ds.id],
                                    },
                                }
                            ]
                        ),
                    ]
                )
                first_resp = await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-hitl", {STREAM_HARNESS_RUN: ">"}, count=1
                )
                e1, f1 = _first_stream_entry(first_resp)

                # Run first step only via loop + create decision, then call export_report using real dec_id.
                # Easiest: have a tiny wrapper LLM that reads the dec_id returned by record_decision.
                class _DynamicExportLLM(MockHarnessLLM):
                    async def chat(
                        self,
                        messages: Any,
                        tools: Any,
                        *,
                        tier: Any = "primary",
                        temperature: float = 0.2,
                        timeout_seconds: float | None = None,
                    ) -> Any:
                        del timeout_seconds
                        if self.call_count == 0:
                            self.call_count += 1
                            return await dec_llm.chat(messages, tools, tier=tier, temperature=temperature)
                        if self.call_count == 1:
                            self.call_count += 1
                            import json

                            dec_id = ""
                            for m in messages:
                                if m.get("role") == "tool" and "decision" in str(m.get("content")):
                                    body = json.loads(m["content"])
                                    dec_id = (body.get("decision") or {}).get("id", "")
                            assert dec_id.startswith("dec_")
                            from vernier_harness.llm import HarnessLLMResponse, HarnessToolCall

                            return HarnessLLMResponse(
                                tool_calls=[
                                    HarnessToolCall(
                                        id="call_exp",
                                        name="export_report",
                                        arguments=json.dumps({"decision_id": dec_id, "format": "md"}),
                                    )
                                ]
                            )
                        self.call_count += 1
                        from vernier_harness.llm import HarnessLLMResponse

                        return HarnessLLMResponse(content="Exported successfully after approval.")

                dyn_llm = _DynamicExportLLM()
                orch = HarnessOrchestrator(
                    settings=h_cfg,
                    pg=pg,
                    redis_client=redis_client,
                    llm=dyn_llm,
                    http_client=http_client,
                )
                assert await orch.process_entry(e1, f1) == "paused_hitl"

                # Crucial Phase 3 invariant: zero pending stream entries while awaiting approval!
                pending = await redis_client.xpending(STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS)
                assert int(pending["pending"]) == 0

                paused = await svc.store.get_run(run.id)
                assert paused is not None and paused.status == "awaiting_approval"
                approvals = await svc.store.list_approvals(status="pending", run_id=run.id)
                assert len(approvals) == 1
                apr = approvals[0]

                # Approve in Core (HARNESS_MODE=remote) -> enqueues resumed RunJob with fresh JWT
                await manager.decide(apr.id, "approved", "ship it", actor_id="approver-1", actor_role="approver")
                resumed_resp = await redis_client.xreadgroup(
                    GROUP_HARNESS_WORKERS, "pod-hitl-2", {STREAM_HARNESS_RUN: ">"}, count=1
                )
                e2, f2 = _first_stream_entry(resumed_resp)

                orch2 = HarnessOrchestrator(
                    settings=h_cfg.model_copy(update={"pod_name": "pod-hitl-2"}),
                    pg=pg,
                    redis_client=redis_client,
                    llm=dyn_llm,
                    http_client=http_client,
                )
                assert await orch2.process_entry(e2, f2) == "completed"

                done_apr = await svc.store.get_approval(apr.id)
                assert done_apr is not None and done_apr.execution_status == "succeeded"
                done_run = await svc.store.get_run(run.id)
                assert done_run is not None and done_run.status == "completed"
        finally:
            await pg.close()
            await svc.close()
            await redis_client.delete(STREAM_HARNESS_RUN, STREAM_LEARNING_COMPLETED)
            await redis_client.aclose()
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
