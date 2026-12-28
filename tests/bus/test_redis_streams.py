"""Tests for `RedisEventBus`, Streams consumer groups, `XAUTOCLAIM`, and multi-replica SSE."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.models import Run, new_id, utcnow
from omni_bi.services import build_services
from omni_bi.store.redis_bus import RedisEventBus
from omni_bi.store.redis_setup import (
    CHANNEL_PLUGINS_RELOADED,
    GROUP_HARNESS_WORKERS,
    STREAM_HARNESS_RUN,
    ensure_redis_streams,
)

ROOT = Path(__file__).resolve().parents[2]


async def test_redis_streams_and_control_pubsub() -> None:
    redis_url = os.environ.get("OMNI_TEST_REDIS_URL")
    if not redis_url:
        pytest.skip("OMNI_TEST_REDIS_URL not set")

    import redis.asyncio as aioredis

    client = aioredis.from_url(redis_url)
    try:
        # Idempotent consumer-group setup (ignores BUSYGROUP)
        await ensure_redis_streams(client)
        await ensure_redis_streams(client)

        from omni_bi.store.sqlite_store import SQLiteStore

        # Use in-memory SQLite store for unit check of Streams + Pub/Sub helpers
        store = SQLiteStore(":memory:", embedding_dim=64)
        bus = RedisEventBus(store, client)
        try:
            assert await bus.ping()
            entry_id = await bus.enqueue_stream(STREAM_HARNESS_RUN, {"run_id": "run_test_1"})
            entries = await bus.read_group(
                STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, "pod-a", count=10, block_ms=100
            )
            matched = [e for e in entries if e[0] == entry_id]
            assert matched and matched[0][1]["run_id"] == "run_test_1"

            # Un-ACKed entry reclaimed by pod-b via XAUTOCLAIM after idle window
            await asyncio.sleep(0.05)
            reclaimed = await bus.autoclaim(
                STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, "pod-b", min_idle_ms=10, count=20
            )
            assert any(e[0] == entry_id for e in reclaimed)
            assert await bus.ack(STREAM_HARNESS_RUN, GROUP_HARNESS_WORKERS, entry_id) == 1
            await client.xdel(STREAM_HARNESS_RUN, entry_id)

            # Control channel broadcast
            async with bus.subscribe_control(CHANNEL_PLUGINS_RELOADED) as q:
                await bus.publish_control(CHANNEL_PLUGINS_RELOADED, {"plugin_id": "demo"})
                msg = await asyncio.wait_for(q.get(), timeout=2.0)
                assert msg == {"plugin_id": "demo"}
        finally:
            await store.close()
    finally:
        await client.aclose()


async def test_multi_replica_sse_fanout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    redis_url = os.environ.get("OMNI_TEST_REDIS_URL")
    if not pg_url or not redis_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL and OMNI_TEST_REDIS_URL required")

    import asyncpg
    from alembic.config import Config

    from alembic import command
    from omni_bi.store.postgres_base import normalize_asyncpg_dsn

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_sse"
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

        def _settings(sub: str) -> Settings:
            return Settings(
                _env_file=None,  # pyright: ignore[reportCallIssue]
                omni_data_dir=tmp_path / sub,
                llm_provider="mock",
                embedding_dim=64,
                store_backend="postgres",
                blob_backend="local",
                bus_backend="redis",
                omni_database_url=target_dsn,
                redis_url=redis_url,
            )

        svc_a = await build_services(_settings("replica_a"))
        svc_b = await build_services(_settings("replica_b"))
        try:
            app_b: FastAPI = create_app(svc_b.settings, services=svc_b)
            async with app_b.router.lifespan_context(app_b):
                thr = await svc_a.store.create_thread("sse")
                run = Run(
                    id=new_id("run"),
                    thread_id=thr.id,
                    prompt="cross replica",
                    status="running",
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                await svc_a.store.create_run(run)
                assert svc_a.bus is not None

                collected: list[str] = []

                async def _consume() -> None:
                    transport = ASGITransport(app=app_b)
                    async with (
                        AsyncClient(transport=transport, base_url="http://replica-b") as client,
                        client.stream("GET", f"/v1/runs/{run.id}/stream") as resp,
                    ):
                        assert resp.status_code == 200
                        async for line in resp.aiter_lines():
                            if line.startswith("event: "):
                                collected.append(line.removeprefix("event: "))
                            if "run_completed" in collected:
                                break

                consumer = asyncio.create_task(_consume())
                await asyncio.sleep(0.2)
                await svc_a.bus.publish(run.id, "step_started", {"step_id": "s1", "kind": "llm", "label": "think"})
                await svc_a.store.update_run(run.id, status="completed")
                await svc_a.bus.publish(run.id, "run_completed", {"final_answer": "ok"})
                await asyncio.wait_for(consumer, timeout=5.0)
                assert collected == ["step_started", "run_completed"]
        finally:
            await svc_a.close()
            await svc_b.close()
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
