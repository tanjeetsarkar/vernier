"""Transactional store for learned rules, playbooks, and the adaptation audit."""

import json
import re
import sqlite3

from omni_bi.learning_models import DecisionOutcomeInput, Playbook, ProjectMemoryEntry, ReviewAction
from omni_bi.models import Decision, utcnow
from omni_bi.project_models import GLOBAL_PROJECT_ID, AdaptationRecord, AdaptationStatus
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_learning_rows import (
    read_adaptation,
    read_memory,
    read_playbook,
    save_adaptation,
    save_memory,
)
from omni_bi.store.sqlite_project_schema import require_project
from omni_bi.store.sqlite_runs import _decision
from omni_bi.store.sqlite_telemetry import restore_source_weight

_PRIVATE_REFERENCE = re.compile(r"\b(?:prj|run|doc|ds|dec|ent|blob)_[\w-]+\b|https?://", re.I)


class LearningMixin(SQLiteBase):
    async def add_learned_memory(self, entry: ProjectMemoryEntry, audit: AdaptationRecord) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            if require_project(conn, entry.project_id)["status"] != "active":
                return False
            if conn.execute("SELECT 1 FROM project_memory WHERE id=?", (entry.id,)).fetchone():
                return False
            save_memory(conn, entry)
            save_adaptation(conn, audit)
            return True

        return await self._call_tx(work)

    async def active_memory(
        self, project_id: str, keywords: list[str], limit: int
    ) -> list[ProjectMemoryEntry]:
        # Quote every term independently; neither an FTS expression nor a SQL clause is user input.
        query = " OR ".join(f'"{term}"' for term in keywords if term.isalnum())
        predicate = (
            "AND m.kind='judgment_rule' AND m.origin!='auto_learned'"
            if (project_id == GLOBAL_PROJECT_ID)
            else ""
        )
        order = (
            "m.title, m.id"
            if project_id == GLOBAL_PROJECT_ID
            else "(f.rank IS NULL), f.rank, m.hit_count DESC, m.id"
        )
        join = (
            "LEFT JOIN (SELECT memory_id, rank FROM project_memory_fts"
            " WHERE project_memory_fts MATCH ? AND project_id=?) f ON f.memory_id=m.id"
            if query
            else "LEFT JOIN (SELECT NULL AS memory_id, NULL AS rank) f ON 0"
        )
        args = (query, project_id, project_id, limit) if query else (project_id, limit)
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT m.* FROM project_memory m {join}"
                f" WHERE m.project_id=? AND m.status='active' {predicate}"
                " AND (f.memory_id IS NOT NULL OR m.trigger_keywords_json='[]')"
                f" ORDER BY {order} LIMIT ?",
                args,
            ).fetchall()
        )
        return [read_memory(row) for row in rows]

    async def mark_memory_used(self, run_id: str, ids: list[str]) -> None:
        def work(conn: sqlite3.Connection) -> None:
            for memory_id in ids:
                inserted = conn.execute(
                    "INSERT INTO project_memory_hits VALUES (?,?) ON CONFLICT DO NOTHING",
                    (memory_id, run_id),
                )
                if inserted.rowcount:
                    conn.execute(
                        "UPDATE project_memory SET hit_count=hit_count+1 WHERE id=?", (memory_id,)
                    )

        if ids:
            await self._call_tx(work)

    async def list_adaptations(
        self, project_id: str, status: AdaptationStatus | None = None
    ) -> list[AdaptationRecord]:
        def work() -> list[AdaptationRecord]:
            project = require_project(self._conn, project_id)
            include = bool(project["include_global_knowledge"]) and status in {None, "active"}
            rows = self._conn.execute(
                "SELECT * FROM adaptations WHERE ((project_id=? AND (? IS NULL OR status=?))"
                " OR (? AND scope='global' AND status='active' AND kind='judgment_rule'))"
                " ORDER BY created_at DESC, id",
                (project_id, status, status, include),
            ).fetchall()
            records = []
            for row in rows:
                record = read_adaptation(row)
                if record.project_id != project_id:
                    record = record.model_copy(
                        update={
                            "project_id": GLOBAL_PROJECT_ID,
                            "evidence_run_ids": [],
                            "before_json": {},
                            "after_json": {
                                k: record.after_json[k]
                                for k in ("title", "rule_text", "status")
                                if k in record.after_json
                            },
                        }
                    )
                records.append(record)
            return records

        return await self._call(work)

    async def review_learning(
        self, project_id: str, adaptation_id: str, action: ReviewAction, *, promote: bool = False
    ) -> AdaptationRecord | None:
        def work(conn: sqlite3.Connection) -> AdaptationRecord | None:
            require_project(conn, project_id, active=True)
            row = conn.execute(
                "SELECT * FROM adaptations WHERE id=? AND project_id=?", (adaptation_id, project_id)
            ).fetchone()
            if row is None:
                return None
            record = read_adaptation(row)
            if action in {"approve", "dismiss"}:
                if record.kind != "judgment_rule" or record.status != "pending_approval":
                    raise ProjectConflictError(
                        "Only pending judgment rules can be approved or dismissed"
                    )
            elif record.status not in {"active", "pending_approval"}:
                raise ProjectConflictError("That adaptation is no longer current")

            state: AdaptationStatus = (
                "active"
                if action == "approve"
                else "disabled"
                if action == "dismiss"
                else "rolled_back"
            )
            after, scope = record.after_json, record.scope
            if record.kind in {"sql_pattern", "judgment_rule"}:
                item = ProjectMemoryEntry.model_validate(record.after_json)
                current = conn.execute(
                    "SELECT * FROM project_memory WHERE id=?", (item.id,)
                ).fetchone()
                if current is None or read_memory(current).updated_at != item.updated_at:
                    raise ProjectConflictError("A newer change to that rule already exists")
                if action == "approve":
                    if promote and _PRIVATE_REFERENCE.search(item.rule_text):
                        raise ProjectConflictError(
                            "Remove project references and URLs before sharing a rule"
                        )
                    if promote:
                        scope = "global"
                    saved = item.model_copy(
                        update={
                            "status": state,
                            "origin": "user_approved",
                            "updated_at": utcnow(),
                            "project_id": GLOBAL_PROJECT_ID if promote else project_id,
                        }
                    )
                    after = saved.model_dump(mode="json")
                elif record.before_json:
                    saved = ProjectMemoryEntry.model_validate(record.before_json)
                else:
                    saved = item.model_copy(update={"status": state, "updated_at": utcnow()})
                save_memory(conn, saved)
            elif record.kind == "playbook_draft":
                conn.execute(
                    "UPDATE playbooks SET status='disabled' WHERE id=? AND project_id=?",
                    (record.target_id, project_id),
                )
            elif record.kind == "source_weight":
                restore_source_weight(conn, row)
            elif record.kind == "working_brief":
                latest = conn.execute(
                    "SELECT id FROM adaptations WHERE project_id=? AND kind='working_brief'"
                    " AND status='active' ORDER BY created_at DESC, id LIMIT 1",
                    (project_id,),
                ).fetchone()
                if latest is None or latest["id"] != record.id:
                    raise ProjectConflictError("A newer working brief already exists")
                updated = conn.execute(
                    "UPDATE projects SET goal_summary=?, updated_at=? WHERE id=? AND goal_summary=?",
                    (
                        record.before_json["goal_summary"],
                        utcnow().isoformat(),
                        project_id,
                        record.after_json["goal_summary"],
                    ),
                )
                if not updated.rowcount:
                    raise ProjectConflictError("A newer working brief already exists")
            else:
                raise ProjectConflictError("That adaptation requires its own rollback path")
            conn.execute(
                "UPDATE adaptations SET status=?, scope=?, after_json=? WHERE id=?",
                (state, scope, json.dumps(after), record.id),
            )
            return record.model_copy(update={"status": state, "scope": scope, "after_json": after})

        return await self._call_tx(work)

    async def draft_playbook(self, playbook: Playbook, audit: AdaptationRecord) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            if require_project(conn, playbook.project_id)["status"] != "active":
                return False
            row = conn.execute(
                "INSERT INTO playbooks (id, project_id, name, description, trigger_pattern, steps_json,"
                " source_run_id, status, created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    playbook.id,
                    playbook.project_id,
                    playbook.name,
                    playbook.description,
                    playbook.trigger_pattern,
                    json.dumps([s.model_dump() for s in playbook.steps]),
                    playbook.source_run_id,
                    playbook.status,
                    playbook.created_at.isoformat(),
                ),
            )
            if row.rowcount:
                save_adaptation(conn, audit)
            return bool(row.rowcount)

        return await self._call_tx(work)

    async def list_playbooks(self, project_id: str) -> list[Playbook]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM playbooks WHERE project_id=? ORDER BY created_at DESC, id",
                (project_id,),
            ).fetchall()
        )
        return [read_playbook(row) for row in rows]

    async def playbook_action(
        self, project_id: str, playbook_id: str, *, activate: bool
    ) -> Playbook:
        def work(conn: sqlite3.Connection) -> Playbook:
            require_project(conn, project_id, active=True)
            params = (playbook_id, project_id)
            row = conn.execute(
                "SELECT * FROM playbooks WHERE id=? AND project_id=?", params
            ).fetchone()
            if row is None:
                raise SourceNotFoundError("playbook not found")
            item = read_playbook(row)
            if item.status == "disabled" or (not activate and item.status != "active"):
                raise ProjectConflictError("Playbook is not active")
            if activate and item.status == "draft":
                item.status = "active"
                conn.execute(
                    "UPDATE playbooks SET status='active' WHERE id=? AND project_id=?", params
                )
                conn.execute(
                    "UPDATE adaptations SET after_json=? WHERE target_id=? AND project_id=?"
                    " AND kind='playbook_draft' AND status='active'",
                    (item.model_dump_json(), *params),
                )
            return item

        return await self._call_tx(work)

    async def count_playbook_use(self, project_id: str, playbook_id: str) -> None:
        await self._call(
            self._conn.execute,
            "UPDATE playbooks SET times_used=times_used+1 WHERE project_id=? AND id=?",
            (project_id, playbook_id),
        )

    async def save_decision_outcome(
        self, project_id: str, decision_id: str, outcome: DecisionOutcomeInput
    ) -> tuple[Decision, bool]:
        def work(conn: sqlite3.Connection) -> tuple[Decision, bool]:
            require_project(conn, project_id, active=True)
            row = conn.execute(
                "SELECT * FROM decisions WHERE project_id=? AND id=?", (project_id, decision_id)
            ).fetchone()
            if row is None:
                raise SourceNotFoundError("decision not found")
            before = _decision(row)
            after = before.model_copy(update=outcome.model_dump(exclude_unset=True))
            if before == after:
                return before, False
            conn.execute(
                "UPDATE decisions SET outcome_status=?, review_at=?, actual_outcome=?,"
                " lessons_learned=? WHERE project_id=? AND id=?",
                (
                    after.outcome_status,
                    after.review_at.isoformat() if after.review_at else None,
                    after.actual_outcome,
                    after.lessons_learned,
                    project_id,
                    decision_id,
                ),
            )
            return after, True

        return await self._call_tx(work)
