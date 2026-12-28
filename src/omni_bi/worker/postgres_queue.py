"""PostgreSQL durable job queue over `worker_jobs` using `FOR UPDATE SKIP LOCKED`."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Self, cast

import asyncpg

from omni_bi.models import new_id, utcnow
from omni_bi.redact import redact_text
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from omni_bi.worker.queue import Job, JobStatus


def _iso_utc(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _row_to_job(row: asyncpg.Record) -> Job:
    return Job(
        id=str(row["id"]),
        task_type=str(row["task_type"]),
        payload=json.loads(str(row["payload_json"])),
        idempotency_key=str(row["idempotency_key"]),
        status=row["status"],
        attempts=int(row["attempts"]),
        max_retries=int(row["max_retries"]),
        run_after=datetime.fromisoformat(str(row["run_after"])),
        locked_by=str(row["locked_by"]) if row["locked_by"] is not None else None,
        locked_at=(
            datetime.fromisoformat(str(row["locked_at"])) if row["locked_at"] is not None else None
        ),
        result=json.loads(str(row["result_json"])) if row["result_json"] is not None else None,
        error=str(row["error"]) if row["error"] is not None else None,
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


class PostgresJobQueue:
    """Multi-pod-safe PostgreSQL job queue sharing `worker_jobs` (Alembic migration `0003`)."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        owns_pool: bool = False,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._pool = pool
        self._owns_pool = owns_pool
        self._clock = clock

    @classmethod
    async def create(
        cls,
        dsn: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
        clock: Callable[[], datetime] = utcnow,
    ) -> Self:
        pool = await asyncpg.create_pool(
            normalize_asyncpg_dsn(dsn),
            min_size=max(1, min_size),
            max_size=max(min_size, max_size),
        )
        return cls(pool, owns_pool=True, clock=clock)

    async def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
        max_retries: int = 3,
        run_after: datetime | None = None,
    ) -> Job:
        """Enqueue a job, returning the existing record if `idempotency_key` already exists."""
        if not idempotency_key.strip():
            raise ValueError("idempotency_key must not be empty")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

        now = self._clock()
        now_iso = _iso_utc(now)
        run_after_iso = _iso_utc(run_after or now)
        job_id = new_id("wjb")
        payload_json = json.dumps(payload, sort_keys=True, default=str)

        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO worker_jobs (
                        id, task_type, payload_json, idempotency_key, status,
                        attempts, max_retries, run_after, created_at, updated_at
                    ) VALUES ($1, $2, $3, $4, 'queued', 0, $5, $6, $7, $8)
                    ON CONFLICT(idempotency_key) DO NOTHING""",
                    job_id,
                    task_type,
                    payload_json,
                    idempotency_key,
                    max_retries,
                    run_after_iso,
                    now_iso,
                    now_iso,
                )
                row = await conn.fetchrow(
                    "SELECT * FROM worker_jobs WHERE idempotency_key=$1",
                    idempotency_key,
                )
                assert row is not None
                return _row_to_job(row)

    async def claim_next(self, worker_id: str) -> Job | None:
        """Atomically claim the oldest due queued job using `FOR UPDATE SKIP LOCKED`."""
        now_iso = _iso_utc(self._clock())
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                candidate_id = await conn.fetchval(
                    """SELECT id FROM worker_jobs
                    WHERE status='queued' AND run_after <= $1
                    ORDER BY run_after, created_at, id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1""",
                    now_iso,
                )
                if candidate_id is None:
                    return None
                row = await conn.fetchrow(
                    """UPDATE worker_jobs
                    SET status='running', attempts=attempts+1, locked_by=$1,
                        locked_at=$2, updated_at=$2
                    WHERE id=$3
                    RETURNING *""",
                    worker_id,
                    now_iso,
                    candidate_id,
                )
                return _row_to_job(row) if row is not None else None

    async def complete(self, job_id: str, result: dict[str, Any] | None = None) -> Job:
        """Mark a job completed and persist its optional JSON result."""
        now_iso = _iso_utc(self._clock())
        result_json = json.dumps(result, default=str) if result is not None else None
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            row = await conn.fetchrow(
                """UPDATE worker_jobs
                SET status='completed', result_json=$1, error=NULL,
                    locked_by=NULL, locked_at=NULL, updated_at=$2
                WHERE id=$3
                RETURNING *""",
                result_json,
                now_iso,
                job_id,
            )
            if row is None:
                raise LookupError(f"job not found: {job_id}")
            return _row_to_job(row)

    async def fail_with_retry(self, job_id: str, error: str, *, retryable: bool = True) -> Job:
        """Schedule a retry with `2^attempt` second backoff, or mark permanently failed."""
        now = self._clock()
        now_iso = _iso_utc(now)
        safe_error = redact_text(error, 1000)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT attempts, max_retries FROM worker_jobs WHERE id=$1 FOR UPDATE",
                    job_id,
                )
                if row is None:
                    raise LookupError(f"job not found: {job_id}")
                attempts = int(row["attempts"])
                max_retries = int(row["max_retries"])
                if retryable and attempts <= max_retries:
                    next_run_iso = _iso_utc(now + timedelta(seconds=2**attempts))
                    updated = await conn.fetchrow(
                        """UPDATE worker_jobs
                        SET status='queued', run_after=$1, error=$2,
                            locked_by=NULL, locked_at=NULL, updated_at=$3
                        WHERE id=$4
                        RETURNING *""",
                        next_run_iso,
                        safe_error,
                        now_iso,
                        job_id,
                    )
                else:
                    updated = await conn.fetchrow(
                        """UPDATE worker_jobs
                        SET status='failed', error=$1,
                            locked_by=NULL, locked_at=NULL, updated_at=$2
                        WHERE id=$3
                        RETURNING *""",
                        safe_error,
                        now_iso,
                        job_id,
                    )
                assert updated is not None
                return _row_to_job(updated)

    async def reclaim_stale_jobs(self, stale_after_seconds: float = 300.0) -> int:
        """Re-queue or terminally fail jobs left in `running` beyond `stale_after_seconds`."""
        now = self._clock()
        now_iso = _iso_utc(now)
        cutoff_iso = _iso_utc(now - timedelta(seconds=stale_after_seconds))
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                rows = await conn.fetch(
                    """SELECT id, attempts, max_retries FROM worker_jobs
                    WHERE status='running' AND locked_at IS NOT NULL AND locked_at <= $1
                    FOR UPDATE SKIP LOCKED""",
                    cutoff_iso,
                )
                for row in rows:
                    attempts = int(row["attempts"])
                    max_retries = int(row["max_retries"])
                    if attempts <= max_retries:
                        next_run_iso = _iso_utc(now + timedelta(seconds=2**attempts))
                        await conn.execute(
                            """UPDATE worker_jobs
                            SET status='queued', run_after=$1, error=$2,
                                locked_by=NULL, locked_at=NULL, updated_at=$3
                            WHERE id=$4""",
                            next_run_iso,
                            "reclaimed after stale worker lock",
                            now_iso,
                            row["id"],
                        )
                    else:
                        await conn.execute(
                            """UPDATE worker_jobs
                            SET status='failed', error=$1,
                                locked_by=NULL, locked_at=NULL, updated_at=$2
                            WHERE id=$3""",
                            "failed after stale worker lock exhausted retries",
                            now_iso,
                            row["id"],
                        )
                return len(rows)

    async def get(self, job_id: str) -> Job | None:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            row = await conn.fetchrow("SELECT * FROM worker_jobs WHERE id=$1", job_id)
            return _row_to_job(row) if row is not None else None

    async def count(self, status: JobStatus | None = None) -> int:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            if status is None:
                val = await conn.fetchval("SELECT COUNT(*) FROM worker_jobs")
            else:
                val = await conn.fetchval(
                    "SELECT COUNT(*) FROM worker_jobs WHERE status=$1", status
                )
            return int(val or 0)

    async def close(self) -> None:
        if self._owns_pool:
            await self._pool.close()
