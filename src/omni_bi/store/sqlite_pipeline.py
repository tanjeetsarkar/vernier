"""SQLite persistence for Medallion `pipeline_runs`, `sync_schedules`, and `dlq_records`."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from omni_bi.pipeline.models import (
    DlqRecord,
    PipelineRun,
    PipelineStage,
    QualityCheckResult,
    SyncSchedule,
)
from omni_bi.store.sqlite_base import SQLiteBase

PIPELINE_DDL = """
CREATE TABLE IF NOT EXISTS sync_schedules (
    schedule_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_id TEXT NOT NULL,
    ingestor_name TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    config_encrypted TEXT NOT NULL,
    cursor_state_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    next_run_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sync_schedules_project_source
    ON sync_schedules(project_id, source_id);
CREATE INDEX IF NOT EXISTS idx_sync_schedules_due
    ON sync_schedules(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    stage TEXT NOT NULL DEFAULT 'queued',
    bronze_hash TEXT,
    silver_snapshot_path TEXT,
    rows_ingested INTEGER NOT NULL DEFAULT 0,
    rows_quarantined INTEGER NOT NULL DEFAULT 0,
    quality_checks_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_lookup
    ON pipeline_runs(project_id, source_id, started_at);

CREATE TABLE IF NOT EXISTS dlq_records (
    dlq_id TEXT PRIMARY KEY,
    pipeline_run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
    source_id TEXT NOT NULL,
    row_index INTEGER,
    raw_payload_json TEXT NOT NULL,
    error_code TEXT NOT NULL,
    error_detail TEXT NOT NULL,
    replayed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dlq_records_source_replayed
    ON dlq_records(source_id, replayed);
"""

_EDITABLE_RUN_FIELDS = frozenset(
    {
        "stage",
        "bronze_hash",
        "silver_snapshot_path",
        "rows_ingested",
        "rows_quarantined",
        "quality_checks",
        "error_message",
        "completed_at",
    }
)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt is not None else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _row_to_pipeline_run(row: sqlite3.Row) -> PipelineRun:
    raw_checks = json.loads(str(row["quality_checks_json"]))
    return PipelineRun(
        run_id=str(row["run_id"]),
        project_id=str(row["project_id"]),
        source_id=str(row["source_id"]),
        idempotency_key=str(row["idempotency_key"]),
        stage=PipelineStage(str(row["stage"])),
        bronze_hash=str(row["bronze_hash"]) if row["bronze_hash"] is not None else None,
        silver_snapshot_path=(
            str(row["silver_snapshot_path"]) if row["silver_snapshot_path"] is not None else None
        ),
        rows_ingested=int(row["rows_ingested"]),
        rows_quarantined=int(row["rows_quarantined"]),
        quality_checks=[QualityCheckResult.model_validate(c) for c in raw_checks],
        error_message=str(row["error_message"]) if row["error_message"] is not None else None,
        started_at=datetime.fromisoformat(str(row["started_at"])),
        completed_at=_dt(str(row["completed_at"]) if row["completed_at"] is not None else None),
    )


def _row_to_sync_schedule(row: sqlite3.Row) -> SyncSchedule:
    return SyncSchedule(
        schedule_id=str(row["schedule_id"]),
        project_id=str(row["project_id"]),
        source_id=str(row["source_id"]),
        ingestor_name=str(row["ingestor_name"]),
        cron_expr=str(row["cron_expr"]),
        config_encrypted=str(row["config_encrypted"]),
        cursor_state_json=str(row["cursor_state_json"]),
        enabled=bool(row["enabled"]),
        last_run_at=_dt(str(row["last_run_at"]) if row["last_run_at"] is not None else None),
        next_run_at=_dt(str(row["next_run_at"]) if row["next_run_at"] is not None else None),
    )


def _row_to_dlq_record(row: sqlite3.Row) -> DlqRecord:
    return DlqRecord(
        dlq_id=str(row["dlq_id"]),
        pipeline_run_id=str(row["pipeline_run_id"]),
        source_id=str(row["source_id"]),
        row_index=int(row["row_index"]) if row["row_index"] is not None else None,
        raw_payload_json=str(row["raw_payload_json"]),
        error_code=str(row["error_code"]),
        error_detail=str(row["error_detail"]),
        replayed=bool(row["replayed"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


class PipelineMixin(SQLiteBase):
    """CRUD and idempotency operations for pipeline runs, schedules, and DLQ records."""

    def _init_schema(self) -> None:
        super()._init_schema()
        with self._lock:
            self._conn.executescript(PIPELINE_DDL)

    # --- pipeline_runs ---------------------------------------------------------------------

    async def create_pipeline_run(self, run: PipelineRun) -> PipelineRun:
        checks_json = json.dumps([c.model_dump(mode="json") for c in run.quality_checks])

        def work(conn: sqlite3.Connection) -> PipelineRun:
            conn.execute(
                """INSERT INTO pipeline_runs (
                    run_id, project_id, source_id, idempotency_key, stage,
                    bronze_hash, silver_snapshot_path, rows_ingested, rows_quarantined,
                    quality_checks_json, error_message, started_at, completed_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(idempotency_key) DO NOTHING""",
                (
                    run.run_id,
                    run.project_id,
                    run.source_id,
                    run.idempotency_key,
                    str(run.stage),
                    run.bronze_hash,
                    run.silver_snapshot_path,
                    run.rows_ingested,
                    run.rows_quarantined,
                    checks_json,
                    run.error_message,
                    _iso(run.started_at),
                    _iso(run.completed_at),
                ),
            )
            row = conn.execute(
                "SELECT * FROM pipeline_runs WHERE idempotency_key=?", (run.idempotency_key,)
            ).fetchone()
            assert row is not None
            return _row_to_pipeline_run(row)

        return await self._call_tx(work)

    async def get_pipeline_run(self, run_id: str) -> PipelineRun | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM pipeline_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        )
        return _row_to_pipeline_run(row) if row is not None else None

    async def get_pipeline_run_by_idempotency_key(
        self, idempotency_key: str
    ) -> PipelineRun | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM pipeline_runs WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        )
        return _row_to_pipeline_run(row) if row is not None else None

    async def update_pipeline_run(self, run_id: str, **fields: Any) -> PipelineRun:
        unknown = set(fields) - _EDITABLE_RUN_FIELDS
        if unknown:
            raise ValueError(f"unknown pipeline_run fields: {sorted(unknown)}")
        if not fields:
            existing = await self.get_pipeline_run(run_id)
            if existing is None:
                raise LookupError(f"pipeline run not found: {run_id}")
            return existing

        columns: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "stage":
                columns["stage"] = str(PipelineStage(value))
            elif key == "quality_checks":
                columns["quality_checks_json"] = json.dumps(
                    [
                        c.model_dump(mode="json") if isinstance(c, QualityCheckResult) else c
                        for c in value
                    ]
                )
            elif key == "completed_at":
                columns["completed_at"] = _iso(value)
            else:
                columns[key] = value

        assignments = ", ".join(f"{col}=?" for col in columns)

        def work(conn: sqlite3.Connection) -> PipelineRun:
            cur = conn.execute(
                f"UPDATE pipeline_runs SET {assignments} WHERE run_id=?",
                (*columns.values(), run_id),
            )
            if cur.rowcount != 1:
                raise LookupError(f"pipeline run not found: {run_id}")
            row = conn.execute("SELECT * FROM pipeline_runs WHERE run_id=?", (run_id,)).fetchone()
            assert row is not None
            return _row_to_pipeline_run(row)

        return await self._call_tx(work)

    async def list_pipeline_runs(
        self,
        *,
        project_id: str | None = None,
        source_id: str | None = None,
        limit: int = 50,
    ) -> list[PipelineRun]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id is not None:
            clauses.append("project_id=?")
            args.append(project_id)
        if source_id is not None:
            clauses.append("source_id=?")
            args.append(source_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM pipeline_runs {where} ORDER BY started_at DESC, run_id DESC LIMIT ?",
                args,
            ).fetchall()
        )
        return [_row_to_pipeline_run(r) for r in rows]

    # --- sync_schedules --------------------------------------------------------------------

    async def upsert_sync_schedule(self, schedule: SyncSchedule) -> SyncSchedule:
        def work(conn: sqlite3.Connection) -> SyncSchedule:
            conn.execute(
                """INSERT INTO sync_schedules (
                    schedule_id, project_id, source_id, ingestor_name, cron_expr,
                    config_encrypted, cursor_state_json, enabled, last_run_at, next_run_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(schedule_id) DO UPDATE SET
                    project_id=excluded.project_id,
                    source_id=excluded.source_id,
                    ingestor_name=excluded.ingestor_name,
                    cron_expr=excluded.cron_expr,
                    config_encrypted=excluded.config_encrypted,
                    cursor_state_json=excluded.cursor_state_json,
                    enabled=excluded.enabled,
                    last_run_at=excluded.last_run_at,
                    next_run_at=excluded.next_run_at""",
                (
                    schedule.schedule_id,
                    schedule.project_id,
                    schedule.source_id,
                    schedule.ingestor_name,
                    schedule.cron_expr,
                    schedule.config_encrypted,
                    schedule.cursor_state_json,
                    int(schedule.enabled),
                    _iso(schedule.last_run_at),
                    _iso(schedule.next_run_at),
                ),
            )
            row = conn.execute(
                "SELECT * FROM sync_schedules WHERE schedule_id=?", (schedule.schedule_id,)
            ).fetchone()
            assert row is not None
            return _row_to_sync_schedule(row)

        return await self._call_tx(work)

    async def get_sync_schedule(self, schedule_id: str) -> SyncSchedule | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM sync_schedules WHERE schedule_id=?", (schedule_id,)
            ).fetchone()
        )
        return _row_to_sync_schedule(row) if row is not None else None

    async def get_sync_schedule_by_source(
        self, project_id: str, source_id: str
    ) -> SyncSchedule | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM sync_schedules WHERE project_id=? AND source_id=? "
                "ORDER BY enabled DESC, schedule_id LIMIT 1",
                (project_id, source_id),
            ).fetchone()
        )
        return _row_to_sync_schedule(row) if row is not None else None

    async def list_sync_schedules(
        self, *, project_id: str | None = None, enabled_only: bool = False
    ) -> list[SyncSchedule]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id is not None:
            clauses.append("project_id=?")
            args.append(project_id)
        if enabled_only:
            clauses.append("enabled=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM sync_schedules {where} ORDER BY schedule_id", args
            ).fetchall()
        )
        return [_row_to_sync_schedule(r) for r in rows]

    async def update_sync_schedule_cursor(
        self,
        schedule_id: str,
        cursor_state_json: str,
        *,
        last_run_at: datetime | None = None,
        next_run_at: datetime | None = None,
    ) -> SyncSchedule | None:
        def work(conn: sqlite3.Connection) -> sqlite3.Row | None:
            sets = ["cursor_state_json=?"]
            args: list[Any] = [cursor_state_json]
            if last_run_at is not None:
                sets.append("last_run_at=?")
                args.append(_iso(last_run_at))
            if next_run_at is not None:
                sets.append("next_run_at=?")
                args.append(_iso(next_run_at))
            args.append(schedule_id)
            cur = conn.execute(
                f"UPDATE sync_schedules SET {', '.join(sets)} WHERE schedule_id=?", args
            )
            if cur.rowcount != 1:
                return None
            return conn.execute(
                "SELECT * FROM sync_schedules WHERE schedule_id=?", (schedule_id,)
            ).fetchone()

        row = await self._call_tx(work)
        return _row_to_sync_schedule(row) if row is not None else None

    # --- dlq_records -----------------------------------------------------------------------

    async def add_dlq_records(self, records: list[DlqRecord]) -> int:
        if not records:
            return 0

        def work(conn: sqlite3.Connection) -> int:
            conn.executemany(
                """INSERT INTO dlq_records (
                    dlq_id, pipeline_run_id, source_id, row_index, raw_payload_json,
                    error_code, error_detail, replayed, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(dlq_id) DO NOTHING""",
                [
                    (
                        r.dlq_id,
                        r.pipeline_run_id,
                        r.source_id,
                        r.row_index,
                        r.raw_payload_json,
                        r.error_code,
                        r.error_detail,
                        int(r.replayed),
                        _iso(r.created_at),
                    )
                    for r in records
                ],
            )
            return len(records)

        return await self._call_tx(work)

    async def get_dlq_record(self, dlq_id: str) -> DlqRecord | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM dlq_records WHERE dlq_id=?", (dlq_id,)
            ).fetchone()
        )
        return _row_to_dlq_record(row) if row is not None else None

    async def list_dlq_records(
        self,
        *,
        source_id: str | None = None,
        pipeline_run_id: str | None = None,
        replayed: bool | None = None,
        limit: int = 100,
    ) -> list[DlqRecord]:
        clauses: list[str] = []
        args: list[Any] = []
        if source_id is not None:
            clauses.append("source_id=?")
            args.append(source_id)
        if pipeline_run_id is not None:
            clauses.append("pipeline_run_id=?")
            args.append(pipeline_run_id)
        if replayed is not None:
            clauses.append("replayed=?")
            args.append(int(replayed))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM dlq_records {where} ORDER BY created_at DESC, dlq_id DESC LIMIT ?",
                args,
            ).fetchall()
        )
        return [_row_to_dlq_record(r) for r in rows]

    async def mark_dlq_replayed(self, dlq_id: str) -> DlqRecord | None:
        def work(conn: sqlite3.Connection) -> sqlite3.Row | None:
            cur = conn.execute("UPDATE dlq_records SET replayed=1 WHERE dlq_id=?", (dlq_id,))
            if cur.rowcount != 1:
                return None
            return conn.execute("SELECT * FROM dlq_records WHERE dlq_id=?", (dlq_id,)).fetchone()

        row = await self._call_tx(work)
        return _row_to_dlq_record(row) if row is not None else None
