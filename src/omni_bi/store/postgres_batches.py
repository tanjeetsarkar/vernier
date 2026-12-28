"""PostgreSQL persistence for Phase 5 `batch_jobs` and `batch_job_items` (migration `0010`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

import asyncpg

from omni_bi.store.postgres_base import PostgresBase, parse_dt_req
from vernier_contracts.batches import BatchJobCounts
from vernier_contracts.jobs import BatchJob, BatchJobStatus, BatchJobType, SubJob, SubJobStatus


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    return json.loads(raw) if isinstance(raw, str) else raw


def _row_to_batch(row: asyncpg.Record) -> BatchJob:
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
        created_at=parse_dt_req(row["created_at"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _row_to_item(row: asyncpg.Record) -> SubJob:
    return SubJob(
        item_id=str(row["item_id"]),
        batch_id=str(row["batch_id"]),
        item_index=int(row["item_index"]),
        payload_json=dict(_parse_json(row["payload_json"], {})),
        status=cast(SubJobStatus, str(row["status"])),
        attempts=int(row["attempts"]),
        max_retries=int(row["max_retries"]),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        result_json=_parse_json(row["result_json"], None),
        error=str(row["error"]) if row["error"] is not None else None,
        updated_at=parse_dt_req(row["updated_at"]),
    )


async def _pg_rollup_batch(
    conn: asyncpg.Connection, batch_id: str, now: datetime
) -> BatchJob:
    row = await conn.fetchrow(
        "SELECT * FROM batch_jobs WHERE batch_id=$1 FOR UPDATE", batch_id
    )
    assert row is not None
    rows = await conn.fetch(
        "SELECT status, COUNT(*) AS cnt FROM batch_job_items WHERE batch_id=$1 GROUP BY status",
        batch_id,
    )
    counts = {str(r["status"]): int(r["cnt"]) for r in rows}
    total = int(row["total_items"])
    completed = counts.get("completed", 0)
    failed = counts.get("failed", 0) + counts.get("dlq", 0)
    in_progress = counts.get("queued", 0) + counts.get("running", 0)
    current = str(row["status"])
    if current == "cancelled":
        status = "cancelled"
    elif in_progress > 0:
        status = "running" if (counts.get("running", 0) > 0 or completed > 0 or failed > 0) else "queued"
    elif total == 0 or completed == total:
        status = "completed"
    elif completed > 0 and failed > 0:
        status = "partial_failed"
    else:
        status = "failed"
    updated = await conn.fetchrow(
        "UPDATE batch_jobs SET status=$1, completed_items=$2, failed_items=$3, updated_at=$4 "
        "WHERE batch_id=$5 RETURNING *",
        status,
        completed,
        failed,
        now,
        batch_id,
    )
    assert updated is not None
    return _row_to_batch(updated)


class PostgresBatchJobsMixin(PostgresBase):
    """Transactional PostgreSQL persistence for `batch_jobs` and `batch_job_items`."""

    async def create_batch_job(
        self, job: BatchJob, items: list[SubJob]
    ) -> tuple[BatchJob, list[SubJob], bool]:
        async with self._tx() as conn:
            existing = await conn.fetchrow(
                "SELECT * FROM batch_jobs WHERE idempotency_key=$1", job.idempotency_key
            )
            if existing is not None:
                found = _row_to_batch(existing)
                rows = await conn.fetch(
                    "SELECT * FROM batch_job_items WHERE batch_id=$1 ORDER BY item_index ASC",
                    found.batch_id,
                )
                return found, [_row_to_item(r) for r in rows], False
            await conn.execute(
                """INSERT INTO batch_jobs (
                    batch_id, project_id, created_by, job_type, status, total_items,
                    completed_items, failed_items, max_in_flight, idempotency_key,
                    created_at, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6,0,0,$7,$8,$9,$10)""",
                job.batch_id,
                job.project_id,
                job.created_by,
                job.job_type,
                job.status,
                len(items),
                job.max_in_flight,
                job.idempotency_key,
                job.created_at.astimezone(UTC),
                job.updated_at.astimezone(UTC),
            )
            for item in items:
                await conn.execute(
                    """INSERT INTO batch_job_items (
                        item_id, batch_id, item_index, payload_json, status, attempts,
                        max_retries, run_id, result_json, error, updated_at
                    ) VALUES ($1,$2,$3,$4::jsonb,$5,$6,$7,$8,$9::jsonb,$10,$11)""",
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
                    item.updated_at.astimezone(UTC),
                )
            return job.model_copy(update={"total_items": len(items)}), items, True

    async def get_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM batch_jobs WHERE batch_id=$1 AND project_id=$2",
                batch_id,
                project_id,
            )
        return _row_to_batch(row) if row is not None else None

    async def list_batch_jobs(
        self, project_id: str, *, status: BatchJobStatus | None = None
    ) -> list[BatchJob]:
        async with self._acquire() as conn:
            if status is not None:
                rows = await conn.fetch(
                    "SELECT * FROM batch_jobs WHERE project_id=$1 AND status=$2 "
                    "ORDER BY created_at DESC",
                    project_id,
                    status,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM batch_jobs WHERE project_id=$1 ORDER BY created_at DESC",
                    project_id,
                )
        return [_row_to_batch(r) for r in rows]

    async def list_batch_items(
        self, batch_id: str, *, status: SubJobStatus | None = None, limit: int = 500
    ) -> list[SubJob]:
        async with self._acquire() as conn:
            if status is not None:
                rows = await conn.fetch(
                    "SELECT * FROM batch_job_items WHERE batch_id=$1 AND status=$2 "
                    "ORDER BY item_index ASC LIMIT $3",
                    batch_id,
                    status,
                    limit,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM batch_job_items WHERE batch_id=$1 "
                    "ORDER BY item_index ASC LIMIT $2",
                    batch_id,
                    limit,
                )
        return [_row_to_item(r) for r in rows]

    async def get_batch_counts(self, batch_id: str) -> BatchJobCounts:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT status, COUNT(*) AS cnt FROM batch_job_items WHERE batch_id=$1 GROUP BY status",
                batch_id,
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
        now = datetime.now(UTC)
        async with self._tx() as conn:
            item = await conn.fetchrow(
                "SELECT * FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
            )
            if item is None or str(item["status"]) != "queued":
                return None, False
            batch_id = str(item["batch_id"])
            parent = await conn.fetchrow(
                "SELECT status, max_in_flight FROM batch_jobs WHERE batch_id=$1 FOR UPDATE",
                batch_id,
            )
            if parent is None or str(parent["status"]) == "cancelled":
                return None, False
            running_cnt = int(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM batch_job_items WHERE batch_id=$1 AND status='running'",
                    batch_id,
                )
            )
            if running_cnt >= int(parent["max_in_flight"]):
                return None, True
            updated = await conn.fetchrow(
                "UPDATE batch_job_items SET status='running', attempts=attempts+1, updated_at=$1 "
                "WHERE item_id=$2 RETURNING *",
                now,
                item_id,
            )
            await _pg_rollup_batch(conn, batch_id, now)
            return (_row_to_item(updated), False) if updated is not None else (None, False)

    async def complete_batch_item(
        self,
        item_id: str,
        *,
        run_id: str | None = None,
        result_json: dict[str, Any] | None = None,
    ) -> BatchJob | None:
        now = datetime.now(UTC)
        async with self._tx() as conn:
            row = await conn.fetchrow(
                "SELECT batch_id FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
            )
            if row is None:
                return None
            await conn.execute(
                "UPDATE batch_job_items SET status='completed', run_id=COALESCE($1, run_id), "
                "result_json=$2::jsonb, error=NULL, updated_at=$3 WHERE item_id=$4",
                run_id,
                json.dumps(result_json) if result_json is not None else None,
                now,
                item_id,
            )
            return await _pg_rollup_batch(conn, str(row["batch_id"]), now)

    async def fail_batch_item(
        self, item_id: str, *, error: str, retryable: bool = True
    ) -> tuple[SubJob | None, BatchJob | None]:
        now = datetime.now(UTC)
        async with self._tx() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
            )
            if row is None:
                return None, None
            next_status: SubJobStatus = (
                "queued"
                if (retryable and int(row["attempts"]) < int(row["max_retries"]))
                else "dlq"
            )
            updated = await conn.fetchrow(
                "UPDATE batch_job_items SET status=$1, error=$2, updated_at=$3 "
                "WHERE item_id=$4 RETURNING *",
                next_status,
                error[:1000],
                now,
                item_id,
            )
            batch = await _pg_rollup_batch(conn, str(row["batch_id"]), now)
            return (_row_to_item(updated) if updated is not None else None), batch

    async def cancel_batch_job(self, batch_id: str, project_id: str) -> BatchJob | None:
        now = datetime.now(UTC)
        async with self._tx() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM batch_jobs WHERE batch_id=$1 AND project_id=$2 FOR UPDATE",
                batch_id,
                project_id,
            )
            if row is None:
                return None
            await conn.execute(
                "UPDATE batch_job_items SET status='failed', error='batch cancelled', updated_at=$1 "
                "WHERE batch_id=$2 AND status='queued'",
                now,
                batch_id,
            )
            await conn.execute(
                "UPDATE batch_jobs SET status='cancelled', updated_at=$1 WHERE batch_id=$2",
                now,
                batch_id,
            )
            return await _pg_rollup_batch(conn, batch_id, now)
