"""PostgreSQL run-state persistence: threads, runs, row-locked monotonic events, views, decisions."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from omni_bi.models import (
    Decision,
    DecisionOption,
    EventType,
    ExecutionProvenance,
    Run,
    RunEvent,
    Thread,
    ViewSpec,
    new_id,
    utcnow,
)
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.base import ProjectConflictError
from omni_bi.store.postgres_base import (
    PostgresBase,
    dumps,
    iso_utc,
    parse_dt,
    parse_dt_req,
    pg_require_project,
)

_RUN_COLUMNS = frozenset(
    {"status", "steps_used", "tokens_used", "tool_calls_used", "active_ms", "final_answer", "error"}
)


def _provenance(raw: str | None) -> ExecutionProvenance | None:
    return ExecutionProvenance.model_validate_json(raw) if raw and raw != "{}" else None


def pg_row_to_run(row: asyncpg.Record) -> Run:
    return Run(
        id=row["id"],
        thread_id=row["thread_id"],
        project_id=row["project_id"],
        prompt=row["prompt"],
        status=row["status"],
        steps_used=row["steps_used"],
        tokens_used=row["tokens_used"],
        tool_calls_used=row["tool_calls_used"],
        active_ms=row["active_ms"],
        final_answer=row["final_answer"],
        error=row["error"],
        provenance=_provenance(row["provenance_json"]),
        created_at=parse_dt_req(row["created_at"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _event(row: asyncpg.Record) -> RunEvent:
    return RunEvent(
        seq=row["seq"],
        run_id=row["run_id"],
        event_type=row["event_type"],
        payload=json.loads(row["payload_json"]),
        created_at=parse_dt_req(row["created_at"]),
    )


def _view(row: asyncpg.Record) -> ViewSpec:
    return ViewSpec(
        id=row["id"],
        run_id=row["run_id"],
        kind=row["kind"],
        title=row["title"],
        spec=json.loads(row["spec_json"]),
        source_ids=json.loads(row["source_ids_json"]),
        provenance=_provenance(row["provenance_json"]),
        created_at=parse_dt_req(row["created_at"]),
    )


def pg_row_to_decision(row: asyncpg.Record) -> Decision:
    return Decision(
        id=row["id"],
        run_id=row["run_id"],
        project_id=row["project_id"],
        title=row["title"],
        recommendation=row["recommendation"],
        rationale=row["rationale"],
        confidence=row["confidence"],
        assumptions=json.loads(row["assumptions_json"]),
        options=[DecisionOption.model_validate(o) for o in json.loads(row["options_json"])],
        evidence_ids=json.loads(row["evidence_ids_json"]),
        created_at=parse_dt_req(row["created_at"]),
        review_at=parse_dt(row["review_at"]),
        outcome_status=row["outcome_status"],
        actual_outcome=row["actual_outcome"],
        lessons_learned=row["lessons_learned"],
    )


class PostgresRunStateMixin(PostgresBase):
    async def create_thread(self, title: str, *, project_id: str = DEFAULT_PROJECT_ID) -> Thread:
        now = utcnow()
        now_iso = now.isoformat()
        thread = Thread(
            id=new_id("thr"), project_id=project_id, title=title, created_at=now, updated_at=now
        )
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            await conn.execute(
                "INSERT INTO threads (id, title, created_at, updated_at, project_id) "
                "VALUES ($1,$2,$3,$4,$5)",
                thread.id,
                thread.title,
                now_iso,
                now_iso,
                project_id,
            )
            await conn.execute(
                "UPDATE projects SET last_active_thread_id=$1, updated_at=$2 WHERE id=$3",
                thread.id,
                now_iso,
                project_id,
            )
        return thread

    async def get_thread(self, thread_id: str) -> Thread | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM threads WHERE id=$1", thread_id)
        return Thread.model_validate(dict(row)) if row else None

    async def list_threads(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Thread]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM threads WHERE project_id=$1 ORDER BY updated_at DESC", project_id
            )
        return [Thread.model_validate(dict(r)) for r in rows]

    async def create_run(self, run: Run) -> None:
        async with self._tx() as conn:
            await pg_require_project(conn, run.project_id, active=True)
            thread = await conn.fetchrow(
                "SELECT project_id FROM threads WHERE id=$1", run.thread_id
            )
            if thread is None or thread["project_id"] != run.project_id:
                raise ProjectConflictError("run must use its thread's project")
            await conn.execute(
                "INSERT INTO runs (id, thread_id, prompt, status, created_at, updated_at, project_id)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7)",
                run.id,
                run.thread_id,
                run.prompt,
                run.status,
                iso_utc(run.created_at),
                iso_utc(run.updated_at),
                run.project_id,
            )
            created_iso = iso_utc(run.created_at)
            await conn.execute(
                "UPDATE threads SET updated_at=$1 WHERE id=$2", created_iso, run.thread_id
            )
            await conn.execute(
                "UPDATE projects SET last_active_thread_id=$1, updated_at=$2 WHERE id=$3",
                run.thread_id,
                created_iso,
                run.project_id,
            )

    async def get_run(self, run_id: str) -> Run | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM runs WHERE id=$1", run_id)
        return pg_row_to_run(row) if row else None

    async def list_runs(self, thread_id: str) -> list[Run]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM runs WHERE thread_id=$1 ORDER BY created_at", thread_id
            )
        return [pg_row_to_run(r) for r in rows]

    async def update_run(self, run_id: str, **fields: Any) -> Run:
        unknown = set(fields) - _RUN_COLUMNS - {"provenance"}
        if unknown:
            raise ValueError(f"unknown run fields: {sorted(unknown)}")
        if "provenance" in fields:
            prov: ExecutionProvenance | None = fields.pop("provenance")
            fields["provenance_json"] = prov.model_dump_json() if prov else "{}"
        fields["updated_at"] = utcnow().isoformat()
        keys = list(fields.keys())
        assignments = ", ".join(f"{k}=${i + 1}" for i, k in enumerate(keys))
        values = [fields[k] for k in keys]
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE runs SET {assignments} WHERE id=${len(keys) + 1} RETURNING *",
                *values,
                run_id,
            )
        assert row is not None
        return pg_row_to_run(row)

    async def get_run_messages(self, run_id: str) -> list[dict[str, Any]]:
        async with self._acquire() as conn:
            raw = await conn.fetchval("SELECT messages_json FROM runs WHERE id=$1", run_id)
        return json.loads(raw) if raw else []

    async def set_run_messages(self, run_id: str, messages: list[dict[str, Any]]) -> None:
        payload = dumps(messages)
        async with self._acquire() as conn:
            await conn.execute(
                "UPDATE runs SET messages_json=$1 WHERE id=$2", payload, run_id
            )

    async def append_event(
        self, run_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> RunEvent:
        """Lock the `runs` row so concurrent replicas always assign gapless monotonic `seq`."""
        created = utcnow()
        body = dumps(payload)
        async with self._tx() as conn:
            await conn.fetchval("SELECT id FROM runs WHERE id=$1 FOR UPDATE", run_id)
            seq = int(
                await conn.fetchval(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=$1", run_id
                )
            )
            await conn.execute(
                "INSERT INTO run_events (run_id, seq, event_type, payload_json, created_at) "
                "VALUES ($1,$2,$3,$4,$5)",
                run_id,
                seq,
                event_type,
                body,
                created.isoformat(),
            )
        return RunEvent(
            seq=seq,
            run_id=run_id,
            event_type=event_type,
            payload=json.loads(body),
            created_at=created,
        )

    async def list_events(self, run_id: str, after_seq: int = 0) -> list[RunEvent]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM run_events WHERE run_id=$1 AND seq>$2 ORDER BY seq",
                run_id,
                after_seq,
            )
        return [_event(r) for r in rows]

    async def recover_interrupted_runs(self) -> list[str]:
        async with self._tx() as conn:
            rows = await conn.fetch(
                "SELECT id FROM runs WHERE status IN ('running','queued')"
            )
            ids = [str(r["id"]) for r in rows]
            await conn.execute(
                "UPDATE approvals SET execution_status='uncertain' WHERE execution_status='running'"
            )
        return ids

    async def add_view(self, view: ViewSpec) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO view_specs (id, run_id, kind, title, spec_json, source_ids_json,"
                " created_at, provenance_json) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
                view.id,
                view.run_id,
                view.kind,
                view.title,
                dumps(view.spec),
                json.dumps(view.source_ids),
                iso_utc(view.created_at),
                view.provenance.model_dump_json() if view.provenance else "{}",
            )

    async def get_view(self, view_id: str, *, project_id: str | None = None) -> ViewSpec | None:
        async with self._acquire() as conn:
            if project_id is not None:
                row = await conn.fetchrow(
                    "SELECT * FROM view_specs WHERE id=$1 "
                    "AND run_id IN (SELECT id FROM runs WHERE project_id=$2)",
                    view_id,
                    project_id,
                )
            else:
                row = await conn.fetchrow("SELECT * FROM view_specs WHERE id=$1", view_id)
        return _view(row) if row else None

    async def list_views(self, run_id: str | None = None) -> list[ViewSpec]:
        async with self._acquire() as conn:
            if run_id:
                rows = await conn.fetch(
                    "SELECT * FROM view_specs WHERE run_id=$1 ORDER BY created_at", run_id
                )
            else:
                rows = await conn.fetch("SELECT * FROM view_specs ORDER BY created_at")
        return [_view(r) for r in rows]

    async def add_decision(self, decision: Decision) -> None:
        d = decision
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO decisions (id, run_id, title, recommendation, rationale, confidence,"
                " assumptions_json, options_json, evidence_ids_json, created_at, project_id)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10, (SELECT project_id FROM runs WHERE id=$11))",
                d.id,
                d.run_id,
                d.title,
                d.recommendation,
                d.rationale,
                d.confidence,
                json.dumps(d.assumptions),
                json.dumps([o.model_dump() for o in d.options]),
                json.dumps(d.evidence_ids),
                iso_utc(d.created_at),
                d.run_id,
            )

    async def get_decision(self, decision_id: str) -> Decision | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM decisions WHERE id=$1", decision_id)
        return pg_row_to_decision(row) if row else None

    async def list_decisions(
        self, run_id: str | None = None, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Decision]:
        async with self._acquire() as conn:
            if run_id:
                rows = await conn.fetch(
                    "SELECT * FROM decisions WHERE project_id=$1 AND run_id=$2 "
                    "ORDER BY created_at DESC",
                    project_id,
                    run_id,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM decisions WHERE project_id=$1 ORDER BY created_at DESC",
                    project_id,
                )
        return [pg_row_to_decision(r) for r in rows]
