"""PostgreSQL persistence for Medallion `pipeline_runs`, `sync_schedules`, and `dlq_records`."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import asyncpg

from omni_bi.pipeline.models import (
    DlqRecord,
    PipelineRun,
    PipelineStage,
    QualityCheckResult,
    SyncSchedule,
)
from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt, parse_dt_req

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


def _row_to_pipeline_run(row: asyncpg.Record) -> PipelineRun:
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
        started_at=parse_dt_req(row["started_at"]),
        completed_at=parse_dt(row["completed_at"]),
    )


def _row_to_sync_schedule(row: asyncpg.Record) -> SyncSchedule:
    return SyncSchedule(
        schedule_id=str(row["schedule_id"]),
        project_id=str(row["project_id"]),
        source_id=str(row["source_id"]),
        ingestor_name=str(row["ingestor_name"]),
        cron_expr=str(row["cron_expr"]),
        config_encrypted=str(row["config_encrypted"]),
        cursor_state_json=str(row["cursor_state_json"]),
        enabled=bool(row["enabled"]),
        last_run_at=parse_dt(row["last_run_at"]),
        next_run_at=parse_dt(row["next_run_at"]),
    )


def _row_to_dlq_record(row: asyncpg.Record) -> DlqRecord:
    return DlqRecord(
        dlq_id=str(row["dlq_id"]),
        pipeline_run_id=str(row["pipeline_run_id"]),
        source_id=str(row["source_id"]),
        row_index=int(row["row_index"]) if row["row_index"] is not None else None,
        raw_payload_json=str(row["raw_payload_json"]),
        error_code=str(row["error_code"]),
        error_detail=str(row["error_detail"]),
        replayed=bool(row["replayed"]),
        created_at=parse_dt_req(row["created_at"]),
    )


class PostgresPipelineMixin(PostgresBase):
    async def create_pipeline_run(self, run: PipelineRun) -> PipelineRun:
        checks_json = json.dumps([c.model_dump(mode="json") for c in run.quality_checks])
        async with self._tx() as conn:
            await conn.execute(
                """INSERT INTO pipeline_runs (
                    run_id, project_id, source_id, idempotency_key, stage,
                    bronze_hash, silver_snapshot_path, rows_ingested, rows_quarantined,
                    quality_checks_json, error_message, started_at, completed_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
                ON CONFLICT(idempotency_key) DO NOTHING""",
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
                iso_utc(run.started_at),
                iso_utc(run.completed_at),
            )
            row = await conn.fetchrow(
                "SELECT * FROM pipeline_runs WHERE idempotency_key=$1", run.idempotency_key
            )
        assert row is not None
        return _row_to_pipeline_run(row)

    async def get_pipeline_run(self, run_id: str) -> PipelineRun | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM pipeline_runs WHERE run_id=$1", run_id)
        return _row_to_pipeline_run(row) if row is not None else None

    async def get_pipeline_run_by_idempotency_key(
        self, idempotency_key: str
    ) -> PipelineRun | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM pipeline_runs WHERE idempotency_key=$1", idempotency_key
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
                columns["completed_at"] = iso_utc(value)
            else:
                columns[key] = value
        keys = list(columns.keys())
        assignments = ", ".join(f"{col}=${i + 1}" for i, col in enumerate(keys))
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE pipeline_runs SET {assignments} WHERE run_id=${len(keys) + 1} RETURNING *",
                *(columns[k] for k in keys),
                run_id,
            )
        if row is None:
            raise LookupError(f"pipeline run not found: {run_id}")
        return _row_to_pipeline_run(row)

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
            args.append(project_id)
            clauses.append(f"project_id=${len(args)}")
        if source_id is not None:
            args.append(source_id)
            clauses.append(f"source_id=${len(args)}")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM pipeline_runs {where} "
                f"ORDER BY started_at DESC, run_id DESC LIMIT ${len(args)}",
                *args,
            )
        return [_row_to_pipeline_run(r) for r in rows]

    async def upsert_sync_schedule(self, schedule: SyncSchedule) -> SyncSchedule:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO sync_schedules (
                    schedule_id, project_id, source_id, ingestor_name, cron_expr,
                    config_encrypted, cursor_state_json, enabled, last_run_at, next_run_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT(schedule_id) DO UPDATE SET
                    project_id=EXCLUDED.project_id,
                    source_id=EXCLUDED.source_id,
                    ingestor_name=EXCLUDED.ingestor_name,
                    cron_expr=EXCLUDED.cron_expr,
                    config_encrypted=EXCLUDED.config_encrypted,
                    cursor_state_json=EXCLUDED.cursor_state_json,
                    enabled=EXCLUDED.enabled,
                    last_run_at=EXCLUDED.last_run_at,
                    next_run_at=EXCLUDED.next_run_at
                RETURNING *""",
                schedule.schedule_id,
                schedule.project_id,
                schedule.source_id,
                schedule.ingestor_name,
                schedule.cron_expr,
                schedule.config_encrypted,
                schedule.cursor_state_json,
                int(schedule.enabled),
                iso_utc(schedule.last_run_at),
                iso_utc(schedule.next_run_at),
            )
        assert row is not None
        return _row_to_sync_schedule(row)

    async def get_sync_schedule(self, schedule_id: str) -> SyncSchedule | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM sync_schedules WHERE schedule_id=$1", schedule_id
            )
        return _row_to_sync_schedule(row) if row is not None else None

    async def get_sync_schedule_by_source(
        self, project_id: str, source_id: str
    ) -> SyncSchedule | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM sync_schedules WHERE project_id=$1 AND source_id=$2 "
                "ORDER BY enabled DESC, schedule_id LIMIT 1",
                project_id,
                source_id,
            )
        return _row_to_sync_schedule(row) if row is not None else None

    async def list_sync_schedules(
        self, *, project_id: str | None = None, enabled_only: bool = False
    ) -> list[SyncSchedule]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id is not None:
            args.append(project_id)
            clauses.append(f"project_id=${len(args)}")
        if enabled_only:
            clauses.append("enabled=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM sync_schedules {where} ORDER BY schedule_id", *args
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
        sets = ["cursor_state_json=$1"]
        args: list[Any] = [cursor_state_json]
        if last_run_at is not None:
            args.append(iso_utc(last_run_at))
            sets.append(f"last_run_at=${len(args)}")
        if next_run_at is not None:
            args.append(iso_utc(next_run_at))
            sets.append(f"next_run_at=${len(args)}")
        args.append(schedule_id)
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE sync_schedules SET {', '.join(sets)} WHERE schedule_id=${len(args)} RETURNING *",
                *args,
            )
        return _row_to_sync_schedule(row) if row is not None else None

    async def add_dlq_records(self, records: list[DlqRecord]) -> int:
        if not records:
            return 0
        async with self._tx() as conn:
            await conn.executemany(
                """INSERT INTO dlq_records (
                    dlq_id, pipeline_run_id, source_id, row_index, raw_payload_json,
                    error_code, error_detail, replayed, created_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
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
                        iso_utc(r.created_at),
                    )
                    for r in records
                ],
            )
        return len(records)

    async def get_dlq_record(self, dlq_id: str) -> DlqRecord | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM dlq_records WHERE dlq_id=$1", dlq_id)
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
            args.append(source_id)
            clauses.append(f"source_id=${len(args)}")
        if pipeline_run_id is not None:
            args.append(pipeline_run_id)
            clauses.append(f"pipeline_run_id=${len(args)}")
        if replayed is not None:
            args.append(int(replayed))
            clauses.append(f"replayed=${len(args)}")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(limit)
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM dlq_records {where} "
                f"ORDER BY created_at DESC, dlq_id DESC LIMIT ${len(args)}",
                *args,
            )
        return [_row_to_dlq_record(r) for r in rows]

    async def mark_dlq_replayed(self, dlq_id: str) -> DlqRecord | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "UPDATE dlq_records SET replayed=1 WHERE dlq_id=$1 RETURNING *", dlq_id
            )
        return _row_to_dlq_record(row) if row is not None else None
