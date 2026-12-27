"""SQLite-backed durable job queue with idempotency keys and exponential backoff."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from omni_bi.models import new_id, utcnow
from omni_bi.redact import redact_text

JobStatus = Literal["queued", "running", "completed", "failed"]

WORKER_JOBS_DDL = """
CREATE TABLE IF NOT EXISTS worker_jobs (
    id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    run_after TEXT NOT NULL,
    locked_by TEXT,
    locked_at TEXT,
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_worker_jobs_claim
    ON worker_jobs(status, run_after, created_at);
"""


def _iso_utc(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat()


def _row_to_job(row: sqlite3.Row) -> Job:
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


class Job(BaseModel):
    """Durable background job record."""

    id: str
    task_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    status: JobStatus = "queued"
    attempts: int = 0
    max_retries: int = 3
    run_after: datetime
    locked_by: str | None = None
    locked_at: datetime | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class JobQueue(Protocol):
    """Backend-agnostic durable worker queue implemented by Postgres and SQLite adapters."""

    async def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str,
        max_retries: int = 3,
        run_after: datetime | None = None,
    ) -> Job: ...

    async def claim_next(self, worker_id: str) -> Job | None: ...
    async def complete(self, job_id: str, result: dict[str, Any] | None = None) -> Job: ...
    async def fail_with_retry(self, job_id: str, error: str, *, retryable: bool = True) -> Job: ...
    async def reclaim_stale_jobs(self, stale_after_seconds: float = 300.0) -> int: ...
    async def get(self, job_id: str) -> Job | None: ...
    async def count(self, status: JobStatus | None = None) -> int: ...
    async def close(self) -> None: ...


class SQLiteJobQueue:
    """Thread-safe, WAL-enabled SQLite durable queue safe for multi-process API + worker access."""

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self.init_schema()

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(WORKER_JOBS_DDL)

    async def _call(self, fn: Callable[[], Any]) -> Any:
        def locked() -> Any:
            with self._lock:
                return fn()

        return await asyncio.to_thread(locked)

    async def _call_tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        def tx() -> Any:
            with self._lock:
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    result = fn(self._conn)
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    raise
                self._conn.execute("COMMIT")
                return result

        return await asyncio.to_thread(tx)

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

        def work(conn: sqlite3.Connection) -> Job:
            conn.execute(
                """INSERT INTO worker_jobs (
                    id, task_type, payload_json, idempotency_key, status,
                    attempts, max_retries, run_after, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING""",
                (
                    job_id,
                    task_type,
                    payload_json,
                    idempotency_key,
                    max_retries,
                    run_after_iso,
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute(
                "SELECT * FROM worker_jobs WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            assert row is not None
            return _row_to_job(row)

        return await self._call_tx(work)

    async def claim_next(self, worker_id: str) -> Job | None:
        """Atomically claim the oldest due queued job, incrementing `attempts`."""
        now_iso = _iso_utc(self._clock())

        def work(conn: sqlite3.Connection) -> Job | None:
            candidate = conn.execute(
                """SELECT id FROM worker_jobs
                WHERE status='queued' AND run_after <= ?
                ORDER BY run_after, created_at, id
                LIMIT 1""",
                (now_iso,),
            ).fetchone()
            if candidate is None:
                return None
            cur = conn.execute(
                """UPDATE worker_jobs
                SET status='running', attempts=attempts+1, locked_by=?, locked_at=?, updated_at=?
                WHERE id=? AND status='queued'""",
                (worker_id, now_iso, now_iso, candidate["id"]),
            )
            if cur.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM worker_jobs WHERE id=?", (candidate["id"],)
            ).fetchone()
            assert row is not None
            return _row_to_job(row)

        return await self._call_tx(work)

    async def complete(self, job_id: str, result: dict[str, Any] | None = None) -> Job:
        """Mark a job completed and persist its optional JSON result."""
        now_iso = _iso_utc(self._clock())
        result_json = json.dumps(result, default=str) if result is not None else None

        def work(conn: sqlite3.Connection) -> Job:
            cur = conn.execute(
                """UPDATE worker_jobs
                SET status='completed', result_json=?, error=NULL, locked_by=NULL, locked_at=NULL,
                    updated_at=?
                WHERE id=?""",
                (result_json, now_iso, job_id),
            )
            if cur.rowcount != 1:
                raise LookupError(f"job not found: {job_id}")
            row = conn.execute("SELECT * FROM worker_jobs WHERE id=?", (job_id,)).fetchone()
            assert row is not None
            return _row_to_job(row)

        return await self._call_tx(work)

    async def fail_with_retry(self, job_id: str, error: str, *, retryable: bool = True) -> Job:
        """Schedule a retry with `2^attempt` second backoff, or mark permanently failed."""
        now = self._clock()
        now_iso = _iso_utc(now)
        safe_error = redact_text(error, 1000)

        def work(conn: sqlite3.Connection) -> Job:
            row = conn.execute("SELECT * FROM worker_jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise LookupError(f"job not found: {job_id}")
            attempts = int(row["attempts"])
            max_retries = int(row["max_retries"])
            if retryable and attempts <= max_retries:
                backoff_seconds = 2**attempts
                next_run_iso = _iso_utc(now + timedelta(seconds=backoff_seconds))
                conn.execute(
                    """UPDATE worker_jobs
                    SET status='queued', run_after=?, error=?, locked_by=NULL, locked_at=NULL,
                        updated_at=?
                    WHERE id=?""",
                    (next_run_iso, safe_error, now_iso, job_id),
                )
            else:
                conn.execute(
                    """UPDATE worker_jobs
                    SET status='failed', error=?, locked_by=NULL, locked_at=NULL, updated_at=?
                    WHERE id=?""",
                    (safe_error, now_iso, job_id),
                )
            updated = conn.execute("SELECT * FROM worker_jobs WHERE id=?", (job_id,)).fetchone()
            assert updated is not None
            return _row_to_job(updated)

        return await self._call_tx(work)

    async def reclaim_stale_jobs(self, stale_after_seconds: float = 300.0) -> int:
        """Re-queue or terminally fail jobs left in `running` beyond `stale_after_seconds`."""
        now = self._clock()
        now_iso = _iso_utc(now)
        cutoff_iso = _iso_utc(now - timedelta(seconds=stale_after_seconds))

        def work(conn: sqlite3.Connection) -> int:
            rows = conn.execute(
                "SELECT id, attempts, max_retries FROM worker_jobs "
                "WHERE status='running' AND locked_at IS NOT NULL AND locked_at <= ?",
                (cutoff_iso,),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"])
                max_retries = int(row["max_retries"])
                if attempts <= max_retries:
                    next_run_iso = _iso_utc(now + timedelta(seconds=2**attempts))
                    conn.execute(
                        """UPDATE worker_jobs
                        SET status='queued', run_after=?, error=?, locked_by=NULL, locked_at=NULL,
                            updated_at=?
                        WHERE id=?""",
                        (next_run_iso, "reclaimed after stale worker lock", now_iso, row["id"]),
                    )
                else:
                    conn.execute(
                        """UPDATE worker_jobs
                        SET status='failed', error=?, locked_by=NULL, locked_at=NULL, updated_at=?
                        WHERE id=?""",
                        ("failed after stale worker lock exhausted retries", now_iso, row["id"]),
                    )
            return len(rows)

        return int(await self._call_tx(work))

    async def get(self, job_id: str) -> Job | None:
        def load() -> Job | None:
            row = self._conn.execute("SELECT * FROM worker_jobs WHERE id=?", (job_id,)).fetchone()
            return _row_to_job(row) if row is not None else None

        return await self._call(load)

    async def count(self, status: JobStatus | None = None) -> int:
        def load() -> int:
            if status is None:
                row = self._conn.execute("SELECT COUNT(*) FROM worker_jobs").fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM worker_jobs WHERE status=?", (status,)
                ).fetchone()
            return int(row[0]) if row is not None else 0

        return int(await self._call(load))

    async def close(self) -> None:
        with self._lock:
            self._conn.close()
