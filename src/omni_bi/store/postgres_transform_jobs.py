"""PostgreSQL durable transform job state, replay events, and expiring cache."""

from __future__ import annotations

from datetime import datetime

import asyncpg

from omni_bi.investigation_models import (
    JobStatus,
    TransformEvent,
    TransformEventType,
    TransformJob,
    TransformResult,
)
from omni_bi.models import utcnow
from omni_bi.store.postgres_base import PostgresBase, pg_require_project, row_count

_EVENTS: dict[JobStatus, TransformEventType] = {
    "queued": "transform_queued",
    "running": "transform_running",
    "completed": "transform_completed",
    "failed": "transform_failed",
}


async def _append_event(conn: asyncpg.Connection, job: TransformJob) -> None:
    await conn.fetchval("SELECT id FROM transform_jobs WHERE id=$1 FOR UPDATE", job.id)
    seq = int(
        await conn.fetchval(
            "SELECT coalesce(max(seq), 0) + 1 FROM transform_job_events WHERE job_id=$1", job.id
        )
    )
    record = TransformEvent(seq=seq, event=_EVENTS[job.status], job=job)
    await conn.execute(
        "INSERT INTO transform_job_events (job_id, seq, payload) VALUES ($1,$2,$3)",
        job.id,
        seq,
        record.model_dump_json(),
    )


class PostgresTransformJobMixin(PostgresBase):
    async def add_transform_job(self, job: TransformJob) -> None:
        async with self._tx() as conn:
            await pg_require_project(conn, job.project_id, active=True)
            await conn.execute(
                "INSERT INTO transform_jobs (id, project_id, entity_id, status, payload) "
                "VALUES ($1,$2,$3,$4,$5)",
                job.id,
                job.project_id,
                job.entity_id,
                job.status,
                job.model_dump_json(),
            )
            await _append_event(conn, job)

    async def transition_transform_job(self, job: TransformJob, expected: JobStatus) -> bool:
        async with self._tx() as conn:
            tag = await conn.execute(
                "UPDATE transform_jobs SET status=$1, payload=$2 WHERE id=$3 AND status=$4",
                job.status,
                job.model_dump_json(),
                job.id,
                expected,
            )
            updated = row_count(tag) > 0
            if updated:
                await _append_event(conn, job)
            return updated

    async def get_transform_job(self, project_id: str, job_id: str) -> TransformJob | None:
        async with self._acquire() as conn:
            payload = await conn.fetchval(
                "SELECT payload FROM transform_jobs WHERE project_id=$1 AND id=$2",
                project_id,
                job_id,
            )
        return TransformJob.model_validate_json(payload) if payload is not None else None

    async def list_transform_events(self, job_id: str, after: int) -> list[TransformEvent]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT payload FROM transform_job_events WHERE job_id=$1 AND seq>$2 ORDER BY seq",
                job_id,
                after,
            )
        return [TransformEvent.model_validate_json(r["payload"]) for r in rows]

    async def recover_transform_jobs(self) -> None:
        async with self._tx() as conn:
            rows = await conn.fetch(
                "SELECT payload FROM transform_jobs WHERE status IN ('queued','running')"
            )
            for row in rows:
                job = TransformJob.model_validate_json(row["payload"])
                job.status = "failed"
                job.finished_at = utcnow()
                job.error = "transform was interrupted by a server restart"
                await conn.execute(
                    "UPDATE transform_jobs SET status=$1, payload=$2 WHERE id=$3",
                    job.status,
                    job.model_dump_json(),
                    job.id,
                )
                await _append_event(conn, job)

    async def get_transform_cached(self, key: str, now: datetime) -> TransformResult | None:
        async with self._acquire() as conn:
            payload = await conn.fetchval(
                "SELECT payload_json FROM transform_cache WHERE cache_key=$1 AND expires_at>$2",
                key,
                now.isoformat(),
            )
        return TransformResult.model_validate_json(payload) if payload is not None else None

    async def save_transform_cached(
        self, key: str, result: TransformResult, now: datetime, expires_at: datetime
    ) -> None:
        async with self._tx() as conn:
            await conn.execute("DELETE FROM transform_cache WHERE expires_at<=$1", now.isoformat())
            await conn.execute(
                """INSERT INTO transform_cache (cache_key, payload_json, expires_at)
                   VALUES ($1,$2,$3)
                   ON CONFLICT(cache_key) DO UPDATE SET
                   payload_json=EXCLUDED.payload_json, expires_at=EXCLUDED.expires_at""",
                key,
                result.model_dump_json(),
                expires_at.isoformat(),
            )
