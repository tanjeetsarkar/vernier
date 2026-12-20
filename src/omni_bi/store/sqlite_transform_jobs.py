"""Durable transform job state, replay records, and expiring result cache."""

from __future__ import annotations

import sqlite3
from datetime import datetime

from omni_bi.investigation_models import (
    JobStatus,
    TransformEvent,
    TransformEventType,
    TransformJob,
    TransformResult,
)
from omni_bi.models import utcnow
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_project_schema import require_project

_EVENTS: dict[JobStatus, TransformEventType] = {
    "queued": "transform_queued",
    "running": "transform_running",
    "completed": "transform_completed",
    "failed": "transform_failed",
}


def _append_event(conn: sqlite3.Connection, job: TransformJob) -> None:
    seq = conn.execute(
        "SELECT coalesce(max(seq),0)+1 FROM transform_job_events WHERE job_id=?", (job.id,)
    ).fetchone()[0]
    record = TransformEvent(seq=seq, event=_EVENTS[job.status], job=job)
    conn.execute(
        "INSERT INTO transform_job_events VALUES(?,?,?)", (job.id, seq, record.model_dump_json())
    )


class TransformJobMixin(SQLiteBase):
    async def add_transform_job(self, job: TransformJob) -> None:
        def work(conn: sqlite3.Connection) -> None:
            require_project(conn, job.project_id, active=True)
            conn.execute(
                "INSERT INTO transform_jobs VALUES(?,?,?,?,?)",
                (job.id, job.project_id, job.entity_id, job.status, job.model_dump_json()),
            )
            _append_event(conn, job)

        await self._call_tx(work)

    async def transition_transform_job(self, job: TransformJob, expected: JobStatus) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            result = conn.execute(
                "UPDATE transform_jobs SET status=?,payload=? WHERE id=? AND status=?",
                (job.status, job.model_dump_json(), job.id, expected),
            )
            if result.rowcount:
                _append_event(conn, job)
            return bool(result.rowcount)

        return await self._call_tx(work)

    async def get_transform_job(self, project_id: str, job_id: str) -> TransformJob | None:
        def load() -> TransformJob | None:
            row = self._conn.execute(
                "SELECT payload FROM transform_jobs WHERE project_id=? AND id=?",
                (project_id, job_id),
            ).fetchone()
            return TransformJob.model_validate_json(row["payload"]) if row else None

        return await self._call(load)

    async def list_transform_events(self, job_id: str, after: int) -> list[TransformEvent]:
        def load() -> list[TransformEvent]:
            rows = self._conn.execute(
                "SELECT payload FROM transform_job_events WHERE job_id=? AND seq>? ORDER BY seq",
                (job_id, after),
            )
            return [TransformEvent.model_validate_json(row["payload"]) for row in rows]

        return await self._call(load)

    async def recover_transform_jobs(self) -> None:
        def recover(conn: sqlite3.Connection) -> None:
            rows = conn.execute(
                "SELECT payload FROM transform_jobs WHERE status IN ('queued','running')"
            ).fetchall()
            for row in rows:
                job = TransformJob.model_validate_json(row["payload"])
                job.status = "failed"
                job.finished_at = utcnow()
                job.error = "transform was interrupted by a server restart"
                conn.execute(
                    "UPDATE transform_jobs SET status=?,payload=? WHERE id=?",
                    (job.status, job.model_dump_json(), job.id),
                )
                _append_event(conn, job)

        await self._call_tx(recover)

    async def get_transform_cached(self, key: str, now: datetime) -> TransformResult | None:
        def load() -> TransformResult | None:
            row = self._conn.execute(
                "SELECT payload_json FROM transform_cache WHERE cache_key=? AND expires_at>?",
                (key, now.isoformat()),
            ).fetchone()
            return TransformResult.model_validate_json(row["payload_json"]) if row else None

        return await self._call(load)

    async def save_transform_cached(
        self, key: str, result: TransformResult, now: datetime, expires_at: datetime
    ) -> None:
        def save(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM transform_cache WHERE expires_at<=?", (now.isoformat(),))
            conn.execute(
                """INSERT INTO transform_cache VALUES(?,?,?) ON CONFLICT(cache_key) DO UPDATE SET
                   payload_json=excluded.payload_json, expires_at=excluded.expires_at""",
                (key, result.model_dump_json(), expires_at.isoformat()),
            )

        await self._call_tx(save)
