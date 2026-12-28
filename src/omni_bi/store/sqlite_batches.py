"""SQLite persistence for Phase 5 `batch_jobs` and `batch_job_items` (migration `0010`)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, cast

from omni_bi.store.sqlite_base import SQLiteBase
from vernier_contracts.batches import BatchJobCounts
from vernier_contracts.jobs import BatchJob, BatchJobStatus, BatchJobType, SubJob, SubJobStatus


def _parse_dt(raw: str) -> datetime:
    return datetime.fromisoformat(raw)


def _row_to_batch(row: sqlite3.Row) -> BatchJob:
    return BatchJob(
        batch_id=str(row["batch_id"]),
        project_id=str(row["project_id"]),
        created_by=str(row["created_by"]),
        job_type=cast(BatchJobType, str(row["job_type"])),
        status=cast(BatchJobStatus, str(row["status"])),
        total_items=int(row["total_items"]),
        completed_items=int(row["completed_items"]),
        failed_items=int(row["failed_items"]),
        max_in_flight=int(row["max_in_flight"]),
        idempotency_key=str(row["idempotency_key"]),
        created_at=_parse_dt(str(row["created_at"])),
        updated_at=_parse_dt(str(row["updated_at"])),
    )


def _row_to_item(row: sqlite3.Row) -> SubJob:
    res_raw = row["result_json"]
    return SubJob(
        item_id=str(row["item_id"]),
        batch_id=str(row["batch_id"]),
        item_index=int(row["item_index"]),
        payload_json=json.loads(str(row["payload_json"])),
        status=cast(SubJobStatus, str(row["status"])),
        attempts=int(row["attempts"]),
        max_retries=int(row["max_retries"]),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        result_json=json.loads(str(res_raw)) if res_raw is not None else None,
        error=str(row["error"]) if row["error"] is not None else None,
        updated_at=_parse_dt(str(row["updated_at"])),
    )


def _rollup_batch(conn: sqlite3.Connection, batch_id: str, now_iso: str) -> BatchJob:
    row = conn.execute("SELECT * FROM batch_jobs WHERE batch_id=?", (batch_id,)).fetchone()
    assert row is not None
    counts = {
        str(r["status"]): int(r["cnt"])
        for r in conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM batch_job_items WHERE batch_id=? GROUP BY status",
            (batch_id,),
        ).fetchall()
    }
    total = int(row["total_items"])
    completed = counts.get("completed", 0)
    failed = counts.get("failed", 0) + counts.get("dlq", 0)
    in_progress = counts.get("queued", 0) + counts.get("running", 0)
    current_status = str(row["status"])
    if current_status == "cancelled":
        status = "cancelled"
    elif in_progress > 0:
        status = "running" if (counts.get("running", 0) > 0 or completed > 0 or failed > 0) else "queued"
    elif total == 0 or completed == total:
        status = "completed"
    elif completed > 0 and failed > 0:
        status = "partial_failed"
    else:
        status = "failed"
    conn.execute(
        "UPDATE batch_jobs SET status=?, completed_items=?, failed_items=?, updated_at=? "
        "WHERE batch_id=?",
        (status, completed, failed, now_iso, batch_id),
    )
    updated = conn.execute("SELECT * FROM batch_jobs WHERE batch_id=?", (batch_id,)).fetchone()
    assert updated is not None
    return _row_to_batch(updated)


class BatchJobsMixin(SQLiteBase):
    """CRUD and atomic item transitions for `batch_jobs` and `batch_job_items`."""

    async def create_batch_job(
        self, job: BatchJob, items: list[SubJob]
    ) -> tuple[BatchJob, list[SubJob], bool]:
        def work(conn: sqlite3.Connection) -> tuple[BatchJob, list[SubJob], bool]:
            existing = conn.execute(
                "SELECT * FROM batch_jobs WHERE idempotency_key=?", (job.idempotency_key,)
            ).fetchone()
            if existing is not None:
                found = _row_to_batch(existing)
                rows = conn.execute(
                    "SELECT * FROM batch_job_items WHERE batch_id=? ORDER BY item_index ASC",
                    (found.batch_id,),
                ).fetchall()
                return found, [_row_to_item(r) for r in rows], False
            conn.execute(
                """INSERT INTO batch_jobs (
                    batch_id, project_id, created_by, job_type, status, total_items,
                    completed_items, failed_items, max_in_flight, idempotency_key,
                    created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job.batch_id,
                    job.project_id,
                    job.created_by,
                    job.job_type,
                    job.status,
                    len(items),
                    0,
                    0,
                    job.max_in_flight,
                    job.idempotency_key,
                    job.created_at.astimezone(UTC).isoformat(),
                    job.updated_at.astimezone(UTC).isoformat(),
                ),
            )
            for item in items:
                conn.execute(
                    """INSERT INTO batch_job_items (
                        item_id, batch_id, item_index, payload_json, status, attempts,
                        max_retries, run_id, result_json, error, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item.item_id,
                        job.batch_id,
                        item.item_index,
                        json.dumps(item.payload_json),
                        item.status,
                        item.attempts,
                        item.max_retries,
                        item.run_id,
                        json.dumps(item.result_json) if item.result_json is not None else None,
                        item.error,
                        item.updated_at.astimezone(UTC).isoformat(),
                    ),
                )
            return job.model_copy(update={"total_items": len(items)}), items, True

        return await self._call_tx(work)

    async def get_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM batch_jobs WHERE batch_id=? AND project_id=?",
                (batch_id, project_id),
            ).fetchone()
        )
        return _row_to_batch(row) if row is not None else None

    async def list_batch_jobs(
        self, project_id: str, *, status: BatchJobStatus | None = None
    ) -> list[BatchJob]:
        if status is not None:
            rows = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM batch_jobs WHERE project_id=? AND status=? ORDER BY created_at DESC",
                    (project_id, status),
                ).fetchall()
            )
        else:
            rows = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM batch_jobs WHERE project_id=? ORDER BY created_at DESC",
                    (project_id,),
                ).fetchall()
            )
        return [_row_to_batch(r) for r in rows]

    async def list_batch_items(
        self, batch_id: str, *, status: SubJobStatus | None = None, limit: int = 500
    ) -> list[SubJob]:
        if status is not None:
            rows = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM batch_job_items WHERE batch_id=? AND status=? "
                    "ORDER BY item_index ASC LIMIT ?",
                    (batch_id, status, limit),
                ).fetchall()
            )
        else:
            rows = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM batch_job_items WHERE batch_id=? ORDER BY item_index ASC LIMIT ?",
                    (batch_id, limit),
                ).fetchall()
            )
        return [_row_to_item(r) for r in rows]

    async def get_batch_counts(self, batch_id: str) -> BatchJobCounts:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM batch_job_items WHERE batch_id=? GROUP BY status",
                (batch_id,),
            ).fetchall()
        )
        counts = {str(r["status"]): int(r["cnt"]) for r in rows}
        return BatchJobCounts(
            queued=counts.get("queued", 0),
            running=counts.get("running", 0),
            completed=counts.get("completed", 0),
            failed=counts.get("failed", 0),
            dlq=counts.get("dlq", 0),
        )

    async def claim_batch_item(self, item_id: str) -> tuple[SubJob | None, bool]:
        """Atomically claim `queued` -> `running`, enforcing parent `max_in_flight`.

        Returns `(claimed_item, deferred_for_concurrency)`.
        """
        now_iso = datetime.now(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> tuple[SubJob | None, bool]:
            item = conn.execute(
                "SELECT * FROM batch_job_items WHERE item_id=?", (item_id,)
            ).fetchone()
            if item is None or str(item["status"]) != "queued":
                return None, False
            batch_id = str(item["batch_id"])
            parent = conn.execute(
                "SELECT status, max_in_flight FROM batch_jobs WHERE batch_id=?", (batch_id,)
            ).fetchone()
            if parent is None or str(parent["status"]) == "cancelled":
                return None, False
            running_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM batch_job_items WHERE batch_id=? AND status='running'",
                    (batch_id,),
                ).fetchone()[0]
            )
            if running_cnt >= int(parent["max_in_flight"]):
                return None, True
            conn.execute(
                "UPDATE batch_job_items SET status='running', attempts=attempts+1, updated_at=? "
                "WHERE item_id=? AND status='queued'",
                (now_iso, item_id),
            )
            _rollup_batch(conn, batch_id, now_iso)
            updated = conn.execute(
                "SELECT * FROM batch_job_items WHERE item_id=?", (item_id,)
            ).fetchone()
            return (_row_to_item(updated), False) if updated is not None else (None, False)

        return await self._call_tx(work)

    async def complete_batch_item(
        self,
        item_id: str,
        *,
        run_id: str | None = None,
        result_json: dict[str, Any] | None = None,
    ) -> BatchJob | None:
        now_iso = datetime.now(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> BatchJob | None:
            row = conn.execute(
                "SELECT batch_id FROM batch_job_items WHERE item_id=?", (item_id,)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE batch_job_items SET status='completed', run_id=COALESCE(?, run_id), "
                "result_json=?, error=NULL, updated_at=? WHERE item_id=?",
                (run_id, json.dumps(result_json) if result_json is not None else None, now_iso, item_id),
            )
            return _rollup_batch(conn, str(row["batch_id"]), now_iso)

        return await self._call_tx(work)

    async def fail_batch_item(
        self, item_id: str, *, error: str, retryable: bool = True
    ) -> tuple[SubJob | None, BatchJob | None]:
        now_iso = datetime.now(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> tuple[SubJob | None, BatchJob | None]:
            row = conn.execute(
                "SELECT * FROM batch_job_items WHERE item_id=?", (item_id,)
            ).fetchone()
            if row is None:
                return None, None
            attempts = int(row["attempts"])
            max_retries = int(row["max_retries"])
            next_status: SubJobStatus = (
                "queued" if (retryable and attempts < max_retries) else "dlq"
            )
            conn.execute(
                "UPDATE batch_job_items SET status=?, error=?, updated_at=? WHERE item_id=?",
                (next_status, error[:1000], now_iso, item_id),
            )
            batch = _rollup_batch(conn, str(row["batch_id"]), now_iso)
            updated = conn.execute(
                "SELECT * FROM batch_job_items WHERE item_id=?", (item_id,)
            ).fetchone()
            return (_row_to_item(updated) if updated is not None else None), batch

        return await self._call_tx(work)

    async def cancel_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None:
        now_iso = datetime.now(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> BatchJob | None:
            row = conn.execute(
                "SELECT * FROM batch_jobs WHERE batch_id=? AND project_id=?",
                (batch_id, project_id),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE batch_job_items SET status='failed', error='batch cancelled', updated_at=? "
                "WHERE batch_id=? AND status='queued'",
                (now_iso, batch_id),
            )
            conn.execute(
                "UPDATE batch_jobs SET status='cancelled', updated_at=? WHERE batch_id=?",
                (now_iso, batch_id),
            )
            return _rollup_batch(conn, batch_id, now_iso)

        return await self._call_tx(work)
