"""Run-state persistence: threads, runs, ordered events, views, and decisions."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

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
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_project_schema import require_project

_RUN_COLUMNS = frozenset(
    {"status", "steps_used", "tokens_used", "tool_calls_used", "active_ms", "final_answer", "error"}
)


def _provenance(raw: str) -> ExecutionProvenance | None:
    return ExecutionProvenance.model_validate_json(raw) if raw and raw != "{}" else None


def row_to_run(row: sqlite3.Row) -> Run:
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
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _event(row: sqlite3.Row) -> RunEvent:
    return RunEvent(
        seq=row["seq"],
        run_id=row["run_id"],
        event_type=row["event_type"],
        payload=json.loads(row["payload_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _view(row: sqlite3.Row) -> ViewSpec:
    return ViewSpec(
        id=row["id"],
        run_id=row["run_id"],
        kind=row["kind"],
        title=row["title"],
        spec=json.loads(row["spec_json"]),
        source_ids=json.loads(row["source_ids_json"]),
        provenance=_provenance(row["provenance_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _decision(row: sqlite3.Row) -> Decision:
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
        created_at=datetime.fromisoformat(row["created_at"]),
        review_at=datetime.fromisoformat(row["review_at"]) if row["review_at"] else None,
        outcome_status=row["outcome_status"],
        actual_outcome=row["actual_outcome"],
        lessons_learned=row["lessons_learned"],
    )


class RunStateMixin(SQLiteBase):
    # --- threads ---------------------------------------------------------------------------

    async def create_thread(self, title: str, *, project_id: str = DEFAULT_PROJECT_ID) -> Thread:
        now = utcnow()
        thread = Thread(
            id=new_id("thr"), project_id=project_id, title=title, created_at=now, updated_at=now
        )

        def work(conn: sqlite3.Connection) -> None:
            require_project(conn, project_id, active=True)
            conn.execute(
                "INSERT INTO threads (id, title, created_at, updated_at, project_id) VALUES (?,?,?,?,?)",
                (thread.id, thread.title, now.isoformat(), now.isoformat(), project_id),
            )
            conn.execute(
                "UPDATE projects SET last_active_thread_id=?, updated_at=? WHERE id=?",
                (thread.id, now.isoformat(), project_id),
            )

        await self._call_tx(work)
        return thread

    async def get_thread(self, thread_id: str) -> Thread | None:
        row = await self._call(
            lambda: self._conn.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
        )
        return Thread.model_validate(dict(row)) if row else None

    async def list_threads(self, *, project_id: str = DEFAULT_PROJECT_ID) -> list[Thread]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM threads WHERE project_id=? ORDER BY updated_at DESC", (project_id,)
            ).fetchall()
        )
        return [Thread.model_validate(dict(r)) for r in rows]

    # --- runs ------------------------------------------------------------------------------

    async def create_run(self, run: Run) -> None:
        def work(conn: sqlite3.Connection) -> None:
            require_project(conn, run.project_id, active=True)
            thread = conn.execute(
                "SELECT project_id FROM threads WHERE id=?", (run.thread_id,)
            ).fetchone()
            if thread is None or thread["project_id"] != run.project_id:
                raise ProjectConflictError("run must use its thread's project")
            conn.execute(
                "INSERT INTO runs (id, thread_id, prompt, status, created_at, updated_at, project_id)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    run.id,
                    run.thread_id,
                    run.prompt,
                    run.status,
                    run.created_at.isoformat(),
                    run.updated_at.isoformat(),
                    run.project_id,
                ),
            )
            conn.execute(
                "UPDATE threads SET updated_at=? WHERE id=?",
                (run.created_at.isoformat(), run.thread_id),
            )
            conn.execute(
                "UPDATE projects SET last_active_thread_id=?, updated_at=? WHERE id=?",
                (run.thread_id, run.created_at.isoformat(), run.project_id),
            )

        await self._call_tx(work)

    async def get_run(self, run_id: str) -> Run | None:
        row = await self._call(
            lambda: self._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        )
        return row_to_run(row) if row else None

    async def list_runs(self, thread_id: str) -> list[Run]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM runs WHERE thread_id=? ORDER BY created_at", (thread_id,)
            ).fetchall()
        )
        return [row_to_run(r) for r in rows]

    async def update_run(self, run_id: str, **fields: Any) -> Run:
        unknown = set(fields) - _RUN_COLUMNS - {"provenance"}
        if unknown:
            raise ValueError(f"unknown run fields: {sorted(unknown)}")
        if "provenance" in fields:
            prov: ExecutionProvenance | None = fields.pop("provenance")
            fields["provenance_json"] = prov.model_dump_json() if prov else "{}"
        fields["updated_at"] = utcnow().isoformat()
        assignments = ", ".join(f"{k}=?" for k in fields)

        def work() -> sqlite3.Row:
            self._conn.execute(
                f"UPDATE runs SET {assignments} WHERE id=?", (*fields.values(), run_id)
            )
            return self._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()

        return row_to_run(await self._call(work))

    async def get_run_messages(self, run_id: str) -> list[dict[str, Any]]:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT messages_json FROM runs WHERE id=?", (run_id,)
            ).fetchone()
        )
        return json.loads(row[0]) if row else []

    async def set_run_messages(self, run_id: str, messages: list[dict[str, Any]]) -> None:
        payload = json.dumps(messages, default=str)
        await self._call(
            lambda: self._conn.execute(
                "UPDATE runs SET messages_json=? WHERE id=?", (payload, run_id)
            )
        )

    async def append_event(
        self, run_id: str, event_type: EventType, payload: dict[str, Any]
    ) -> RunEvent:
        """Persist an event with the next per-run sequence number (atomic)."""
        created = utcnow()
        body = json.dumps(payload, default=str)

        def work(conn: sqlite3.Connection) -> int:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=?", (run_id,)
            ).fetchone()
            seq = int(row[0])
            conn.execute(
                "INSERT INTO run_events VALUES (?,?,?,?,?)",
                (run_id, seq, event_type, body, created.isoformat()),
            )
            return seq

        seq = await self._call_tx(work)
        return RunEvent(
            seq=seq,
            run_id=run_id,
            event_type=event_type,
            payload=json.loads(body),
            created_at=created,
        )

    async def list_events(self, run_id: str, after_seq: int = 0) -> list[RunEvent]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM run_events WHERE run_id=? AND seq>? ORDER BY seq",
                (run_id, after_seq),
            ).fetchall()
        )
        return [_event(r) for r in rows]

    async def recover_interrupted_runs(self) -> list[str]:
        """Mark runs left `running`/`queued` by a crash as failed; flag in-flight actions uncertain."""

        def work(conn: sqlite3.Connection) -> list[str]:
            ids = [
                r[0]
                for r in conn.execute("SELECT id FROM runs WHERE status IN ('running','queued')")
            ]
            conn.execute(
                "UPDATE approvals SET execution_status='uncertain' WHERE execution_status='running'"
            )
            return ids

        return await self._call_tx(work)

    # --- artifacts -------------------------------------------------------------------------

    async def add_view(self, view: ViewSpec) -> None:
        await self._call(
            lambda: self._conn.execute(
                "INSERT INTO view_specs (id, run_id, kind, title, spec_json, source_ids_json,"
                " created_at, provenance_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    view.id,
                    view.run_id,
                    view.kind,
                    view.title,
                    json.dumps(view.spec, default=str),
                    json.dumps(view.source_ids),
                    view.created_at.isoformat(),
                    view.provenance.model_dump_json() if view.provenance else "{}",
                ),
            )
        )

    async def get_view(self, view_id: str, *, project_id: str | None = None) -> ViewSpec | None:
        sql = "SELECT * FROM view_specs WHERE id=?"
        params = (view_id,)
        if project_id is not None:
            sql += " AND run_id IN (SELECT id FROM runs WHERE project_id=?)"
            params = (view_id, project_id)
        row = await self._call(lambda: self._conn.execute(sql, params).fetchone())
        return _view(row) if row else None

    async def list_views(self, run_id: str | None = None) -> list[ViewSpec]:
        sql = (
            "SELECT * FROM view_specs"
            + (" WHERE run_id=?" if run_id else "")
            + " ORDER BY created_at"
        )
        rows = await self._call(
            lambda: self._conn.execute(sql, (run_id,) if run_id else ()).fetchall()
        )
        return [_view(r) for r in rows]

    async def add_decision(self, decision: Decision) -> None:
        d = decision
        await self._call(
            lambda: self._conn.execute(
                "INSERT INTO decisions (id, run_id, title, recommendation, rationale, confidence,"
                " assumptions_json, options_json, evidence_ids_json, created_at, project_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?, (SELECT project_id FROM runs WHERE id=?))",
                (
                    d.id,
                    d.run_id,
                    d.title,
                    d.recommendation,
                    d.rationale,
                    d.confidence,
                    json.dumps(d.assumptions),
                    json.dumps([o.model_dump() for o in d.options]),
                    json.dumps(d.evidence_ids),
                    d.created_at.isoformat(),
                    d.run_id,
                ),
            )
        )

    async def get_decision(self, decision_id: str) -> Decision | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM decisions WHERE id=?", (decision_id,)
            ).fetchone()
        )
        return _decision(row) if row else None

    async def list_decisions(
        self, run_id: str | None = None, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[Decision]:
        sql = (
            "SELECT * FROM decisions WHERE project_id=?"
            + (" AND run_id=?" if run_id else "")
            + " ORDER BY created_at DESC"
        )
        rows = await self._call(
            lambda: self._conn.execute(
                sql, (project_id, run_id) if run_id else (project_id,)
            ).fetchall()
        )
        return [_decision(r) for r in rows]
