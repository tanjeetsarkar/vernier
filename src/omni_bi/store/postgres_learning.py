"""PostgreSQL transactional store for learned rules, playbooks, and adaptation audits."""

from __future__ import annotations

import json
import re

import asyncpg

from omni_bi.learning_models import DecisionOutcomeInput, Playbook, ProjectMemoryEntry, ReviewAction
from omni_bi.models import Decision, utcnow
from omni_bi.project_models import GLOBAL_PROJECT_ID, AdaptationRecord, AdaptationStatus
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.postgres_base import (
    PostgresBase,
    pg_require_project,
    pg_tsquery_or,
    row_count,
)
from omni_bi.store.postgres_projects import pg_read_adaptation
from omni_bi.store.postgres_runs import pg_row_to_decision
from omni_bi.store.postgres_telemetry import pg_restore_source_weight

_PRIVATE_REFERENCE = re.compile(r"\b(?:prj|run|doc|ds|dec|ent|blob)_[\w-]+\b|https?://", re.I)


def _read_memory(row: asyncpg.Record) -> ProjectMemoryEntry:
    fields = dict(row)
    fields["trigger_keywords"] = json.loads(fields.pop("trigger_keywords_json"))
    fields["evidence_run_ids"] = json.loads(fields.pop("evidence_run_ids_json"))
    return ProjectMemoryEntry.model_validate(fields)


def _read_playbook(row: asyncpg.Record) -> Playbook:
    fields = dict(row)
    fields["steps"] = json.loads(fields.pop("steps_json"))
    return Playbook.model_validate(fields)


async def pg_save_adaptation(conn: asyncpg.Connection, record: AdaptationRecord) -> None:
    await conn.execute(
        "INSERT INTO adaptations (id, project_id, scope, kind, summary, target_id, before_json,"
        " after_json, evidence_run_ids_json, status, created_at)"
        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)",
        record.id,
        record.project_id,
        record.scope,
        record.kind,
        record.summary,
        record.target_id,
        json.dumps(record.before_json),
        json.dumps(record.after_json),
        json.dumps(record.evidence_run_ids),
        record.status,
        record.created_at.isoformat(),
    )


async def _save_memory(conn: asyncpg.Connection, item: ProjectMemoryEntry) -> None:
    await conn.execute(
        "INSERT INTO project_memory (id, project_id, kind, title, rule_text, trigger_keywords_json,"
        " evidence_run_ids_json, origin, status, created_at, updated_at)"
        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)"
        " ON CONFLICT(id) DO UPDATE SET project_id=EXCLUDED.project_id, kind=EXCLUDED.kind,"
        " title=EXCLUDED.title, rule_text=EXCLUDED.rule_text,"
        " trigger_keywords_json=EXCLUDED.trigger_keywords_json,"
        " evidence_run_ids_json=EXCLUDED.evidence_run_ids_json, origin=EXCLUDED.origin,"
        " status=EXCLUDED.status, updated_at=EXCLUDED.updated_at",
        item.id,
        item.project_id,
        item.kind,
        item.title,
        item.rule_text,
        json.dumps(item.trigger_keywords),
        json.dumps(item.evidence_run_ids),
        item.origin,
        item.status,
        item.created_at.isoformat(),
        item.updated_at.isoformat(),
    )


class PostgresLearningMixin(PostgresBase):
    async def add_learned_memory(self, entry: ProjectMemoryEntry, audit: AdaptationRecord) -> bool:
        async with self._tx() as conn:
            project = await pg_require_project(conn, entry.project_id)
            if project["status"] != "active":
                return False
            exists = await conn.fetchval("SELECT 1 FROM project_memory WHERE id=$1", entry.id)
            if exists:
                return False
            await _save_memory(conn, entry)
            await pg_save_adaptation(conn, audit)
            return True

    async def active_memory(
        self, project_id: str, keywords: list[str], limit: int
    ) -> list[ProjectMemoryEntry]:
        ts_expr = pg_tsquery_or(" ".join(t for t in keywords if t.isalnum()))
        predicate = (
            "AND m.kind='judgment_rule' AND m.origin!='auto_learned'"
            if project_id == GLOBAL_PROJECT_ID
            else ""
        )
        async with self._acquire() as conn:
            if ts_expr:
                order = (
                    "m.title, m.id"
                    if project_id == GLOBAL_PROJECT_ID
                    else "rk DESC NULLS LAST, m.hit_count DESC, m.id"
                )
                rows = await conn.fetch(
                    f"""WITH q AS (SELECT to_tsquery('english', $1) AS tsq)
                    SELECT m.*,
                           CASE WHEN to_tsvector('english', coalesce(m.title,'') || ' ' ||
                                     coalesce(m.rule_text,'') || ' ' ||
                                     coalesce(m.trigger_keywords_json,'')) @@ q.tsq
                                THEN ts_rank_cd(to_tsvector('english', coalesce(m.title,'') || ' ' ||
                                     coalesce(m.rule_text,'') || ' ' ||
                                     coalesce(m.trigger_keywords_json,'')), q.tsq)
                                ELSE NULL END AS rk
                    FROM project_memory m, q
                    WHERE m.project_id=$2 AND m.status='active' {predicate}
                      AND (
                        to_tsvector('english', coalesce(m.title,'') || ' ' ||
                            coalesce(m.rule_text,'') || ' ' ||
                            coalesce(m.trigger_keywords_json,'')) @@ q.tsq
                        OR m.trigger_keywords_json='[]'
                      )
                    ORDER BY {order} LIMIT $3""",
                    ts_expr,
                    project_id,
                    limit,
                )
            else:
                order = (
                    "m.title, m.id"
                    if project_id == GLOBAL_PROJECT_ID
                    else "m.hit_count DESC, m.id"
                )
                rows = await conn.fetch(
                    f"SELECT m.* FROM project_memory m "
                    f"WHERE m.project_id=$1 AND m.status='active' {predicate} "
                    f"AND m.trigger_keywords_json='[]' ORDER BY {order} LIMIT $2",
                    project_id,
                    limit,
                )
        results: list[ProjectMemoryEntry] = []
        for r in rows:
            data = dict(r)
            data.pop("rk", None)
            data["trigger_keywords"] = json.loads(data.pop("trigger_keywords_json"))
            data["evidence_run_ids"] = json.loads(data.pop("evidence_run_ids_json"))
            results.append(ProjectMemoryEntry.model_validate(data))
        return results

    async def mark_memory_used(self, run_id: str, ids: list[str]) -> None:
        if not ids:
            return
        async with self._tx() as conn:
            for memory_id in ids:
                tag = await conn.execute(
                    "INSERT INTO project_memory_hits (memory_id, run_id) "
                    "VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    memory_id,
                    run_id,
                )
                if row_count(tag):
                    await conn.execute(
                        "UPDATE project_memory SET hit_count=hit_count+1 WHERE id=$1", memory_id
                    )

    async def list_adaptations(
        self, project_id: str, status: AdaptationStatus | None = None
    ) -> list[AdaptationRecord]:
        async with self._acquire() as conn:
            project = await pg_require_project(conn, project_id)
            include = bool(project["include_global_knowledge"]) and status in {None, "active"}
            rows = await conn.fetch(
                "SELECT * FROM adaptations "
                "WHERE ((project_id=$1 AND ($2::text IS NULL OR status=$2::text)) "
                "OR ($3::boolean AND scope='global' AND status='active' AND kind='judgment_rule')) "
                "ORDER BY created_at DESC, id",
                project_id,
                status,
                include,
            )
        records: list[AdaptationRecord] = []
        for row in rows:
            record = pg_read_adaptation(row)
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

    async def review_learning(
        self, project_id: str, adaptation_id: str, action: ReviewAction, *, promote: bool = False
    ) -> AdaptationRecord | None:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            row = await conn.fetchrow(
                "SELECT * FROM adaptations WHERE id=$1 AND project_id=$2 FOR UPDATE",
                adaptation_id,
                project_id,
            )
            if row is None:
                return None
            record = pg_read_adaptation(row)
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
                current = await conn.fetchrow(
                    "SELECT * FROM project_memory WHERE id=$1 FOR UPDATE", item.id
                )
                if current is None or _read_memory(current).updated_at != item.updated_at:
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
                await _save_memory(conn, saved)
            elif record.kind == "playbook_draft":
                await conn.execute(
                    "UPDATE playbooks SET status='disabled' WHERE id=$1 AND project_id=$2",
                    record.target_id,
                    project_id,
                )
            elif record.kind == "source_weight":
                await pg_restore_source_weight(conn, row)
            elif record.kind == "working_brief":
                latest_id = await conn.fetchval(
                    "SELECT id FROM adaptations WHERE project_id=$1 AND kind='working_brief'"
                    " AND status='active' ORDER BY created_at DESC, id LIMIT 1",
                    project_id,
                )
                if latest_id is None or latest_id != record.id:
                    raise ProjectConflictError("A newer working brief already exists")
                tag = await conn.execute(
                    "UPDATE projects SET goal_summary=$1, updated_at=$2 "
                    "WHERE id=$3 AND goal_summary=$4",
                    record.before_json["goal_summary"],
                    utcnow().isoformat(),
                    project_id,
                    record.after_json["goal_summary"],
                )
                if row_count(tag) == 0:
                    raise ProjectConflictError("A newer working brief already exists")
            else:
                raise ProjectConflictError("That adaptation requires its own rollback path")
            await conn.execute(
                "UPDATE adaptations SET status=$1, scope=$2, after_json=$3 WHERE id=$4",
                state,
                scope,
                json.dumps(after),
                record.id,
            )
            return record.model_copy(update={"status": state, "scope": scope, "after_json": after})

    async def draft_playbook(self, playbook: Playbook, audit: AdaptationRecord) -> bool:
        async with self._tx() as conn:
            project = await pg_require_project(conn, playbook.project_id)
            if project["status"] != "active":
                return False
            tag = await conn.execute(
                "INSERT INTO playbooks (id, project_id, name, description, trigger_pattern,"
                " steps_json, source_run_id, status, created_at)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT DO NOTHING",
                playbook.id,
                playbook.project_id,
                playbook.name,
                playbook.description,
                playbook.trigger_pattern,
                json.dumps([s.model_dump() for s in playbook.steps]),
                playbook.source_run_id,
                playbook.status,
                playbook.created_at.isoformat(),
            )
            if row_count(tag):
                await pg_save_adaptation(conn, audit)
                return True
            return False

    async def list_playbooks(self, project_id: str) -> list[Playbook]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM playbooks WHERE project_id=$1 ORDER BY created_at DESC, id",
                project_id,
            )
        return [_read_playbook(r) for r in rows]

    async def playbook_action(
        self, project_id: str, playbook_id: str, *, activate: bool
    ) -> Playbook:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            row = await conn.fetchrow(
                "SELECT * FROM playbooks WHERE id=$1 AND project_id=$2 FOR UPDATE",
                playbook_id,
                project_id,
            )
            if row is None:
                raise SourceNotFoundError("playbook not found")
            item = _read_playbook(row)
            if item.status == "disabled" or (not activate and item.status != "active"):
                raise ProjectConflictError("Playbook is not active")
            if activate and item.status == "draft":
                item.status = "active"
                await conn.execute(
                    "UPDATE playbooks SET status='active' WHERE id=$1 AND project_id=$2",
                    playbook_id,
                    project_id,
                )
                await conn.execute(
                    "UPDATE adaptations SET after_json=$1 WHERE target_id=$2 AND project_id=$3"
                    " AND kind='playbook_draft' AND status='active'",
                    item.model_dump_json(),
                    playbook_id,
                    project_id,
                )
            return item

    async def count_playbook_use(self, project_id: str, playbook_id: str) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "UPDATE playbooks SET times_used=times_used+1 WHERE project_id=$1 AND id=$2",
                project_id,
                playbook_id,
            )

    async def save_decision_outcome(
        self, project_id: str, decision_id: str, outcome: DecisionOutcomeInput
    ) -> tuple[Decision, bool]:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            row = await conn.fetchrow(
                "SELECT * FROM decisions WHERE project_id=$1 AND id=$2 FOR UPDATE",
                project_id,
                decision_id,
            )
            if row is None:
                raise SourceNotFoundError("decision not found")
            before = pg_row_to_decision(row)
            after = before.model_copy(update=outcome.model_dump(exclude_unset=True))
            if before == after:
                return before, False
            await conn.execute(
                "UPDATE decisions SET outcome_status=$1, review_at=$2, actual_outcome=$3,"
                " lessons_learned=$4 WHERE project_id=$5 AND id=$6",
                after.outcome_status,
                after.review_at.isoformat() if after.review_at else None,
                after.actual_outcome,
                after.lessons_learned,
                project_id,
                decision_id,
            )
            return after, True
