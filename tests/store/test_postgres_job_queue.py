"""PostgreSQL `PostgresJobQueue` (`FOR UPDATE SKIP LOCKED`), zero-SQLite services, and doctor."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from omni_bi.cli import run_doctor_checks
from omni_bi.config import Settings
from omni_bi.services import build_services
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from omni_bi.worker.postgres_queue import PostgresJobQueue

ROOT = Path(__file__).resolve().parents[2]


async def test_postgres_job_queue_and_zero_sqlite_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_pg_queue"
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

        now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
        clock_now = [now]

        q_a = await PostgresJobQueue.create(target_dsn, clock=lambda: clock_now[0])
        q_b = await PostgresJobQueue.create(target_dsn, clock=lambda: clock_now[0])
        try:
            j1 = await q_a.enqueue("noop", {"n": 1}, idempotency_key="k1", max_retries=1)
            j1_dup = await q_a.enqueue("noop", {"n": 999}, idempotency_key="k1", max_retries=1)
            assert j1_dup.id == j1.id
            assert j1_dup.payload == {"n": 1}

            # Concurrent SKIP LOCKED claim across two workers must return the job only once.
            claims = await asyncio.gather(q_a.claim_next("w-a"), q_b.claim_next("w-b"))
            claimed = [c for c in claims if c is not None]
            assert len(claimed) == 1
            assert claimed[0].id == j1.id
            assert claimed[0].attempts == 1

            # Retry backoff then terminal failure.
            retried = await q_a.fail_with_retry(j1.id, "boom 1", retryable=True)
            assert retried.status == "queued"
            assert retried.run_after == now + timedelta(seconds=2)
            assert await q_a.claim_next("w-a") is None

            clock_now[0] = now + timedelta(seconds=3)
            reclaimed_run = await q_b.claim_next("w-b")
            assert reclaimed_run is not None and reclaimed_run.attempts == 2
            failed = await q_b.fail_with_retry(j1.id, "boom 2", retryable=True)
            assert failed.status == "failed"

            # Stale lock reclaim + completion.
            j2 = await q_a.enqueue("noop", {"n": 2}, idempotency_key="k2", max_retries=2)
            c2 = await q_a.claim_next("w-a")
            assert c2 is not None and c2.id == j2.id
            clock_now[0] = now + timedelta(seconds=600)
            assert await q_b.reclaim_stale_jobs(stale_after_seconds=120) == 1
            clock_now[0] = now + timedelta(seconds=605)
            c2_again = await q_b.claim_next("w-b")
            assert c2_again is not None and c2_again.id == j2.id
            done = await q_b.complete(j2.id, {"ok": True})
            assert done.status == "completed"
            assert done.result == {"ok": True}
            assert await q_a.count("completed") == 1
        finally:
            await q_a.close()
            await q_b.close()

        # Verify build_services() in Postgres mode uses PostgresJobQueue and never creates omni.db.
        data_dir = tmp_path / "pg_only_data"
        settings = Settings(
            _env_file=None,  # pyright: ignore[reportCallIssue]
            omni_data_dir=data_dir,
            store_backend="postgres",
            blob_backend="local",
            bus_backend="memory",
            omni_database_url=target_dsn,
            llm_provider="mock",
            embedding_dim=64,
        )
        services = await build_services(settings)
        try:
            assert isinstance(services.job_queue, PostgresJobQueue)
            await services.store.set_worker_heartbeat(datetime.now(UTC))
            assert not (data_dir / "omni.db").exists()
        finally:
            await services.close()

        # Verify `run_doctor_checks` inspects PostgreSQL schema & heartbeat directly.
        # Run in a worker thread because `run_doctor_checks` calls `asyncio.run()`.
        checks = {c.name: c for c in await asyncio.to_thread(run_doctor_checks, settings)}
        assert checks["db_migrations"].status == "pass"
        assert "PostgreSQL" in checks["db_migrations"].message
        assert checks["worker_heartbeat"].status == "pass"
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
