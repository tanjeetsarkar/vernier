"""Project lifecycle, shared source links, and reversible automatic renames."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from omni_bi.models import Run, new_id, utcnow
from omni_bi.project_models import (
    DEFAULT_PROJECT_ID,
    AdaptationRecord,
    Project,
    ProjectNameDraft,
    ProjectPatch,
    ProjectSourceKind,
    ProjectStatus,
    ProjectSummary,
    StageMode,
)
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_learning_rows import read_adaptation
from omni_bi.store.sqlite_project_schema import link_source, require_project
from omni_bi.store.sqlite_runs import row_to_run

_SUMMARY = """
SELECT p.*,
    (SELECT count(*) FROM project_sources WHERE project_id=p.id) AS source_count,
    (SELECT count(*) FROM runs WHERE project_id=p.id) AS run_count,
    (SELECT count(*) FROM decisions WHERE project_id=p.id) AS decision_count
FROM projects p
"""
_NAMING_FIELDS = {"name", "name_source", "goal_summary", "domain_tags"}
_VALID_STAGE_MODES: frozenset[str] = frozenset({"report", "ontology", "data"})


def _stage_mode(raw: Any) -> StageMode:
    value = str(raw or "report")
    return value if value in _VALID_STAGE_MODES else "report"  # type: ignore[return-value]


def _project(row: sqlite3.Row) -> ProjectSummary:
    fields = dict(row)
    fields["domain_tags"] = json.loads(fields.pop("domain_tags_json"))
    return ProjectSummary.model_validate(fields)


def _name_state(project: Project) -> dict[str, Any]:
    return project.model_dump(include=_NAMING_FIELDS)


def _summary(conn: sqlite3.Connection, project_id: str) -> ProjectSummary:
    return _project(conn.execute(f"{_SUMMARY} WHERE p.id=?", (project_id,)).fetchone())


class ProjectMixin(SQLiteBase):
    async def create_project(self, name: str | None = None) -> ProjectSummary:
        now = utcnow()
        project = ProjectSummary(
            id=new_id("prj"),
            name=name or "Untitled Project",
            name_locked=name is not None,
            name_source="user_renamed" if name is not None else "default",
            created_at=now,
            updated_at=now,
        )
        await self._call(
            self._conn.execute,
            "INSERT INTO projects (id, name, name_locked, name_source, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                project.id,
                project.name,
                project.name_locked,
                project.name_source,
                now.isoformat(),
                now.isoformat(),
            ),
        )
        return project

    async def get_project(self, project_id: str) -> ProjectSummary | None:
        row = await self._call(
            lambda: self._conn.execute(f"{_SUMMARY} WHERE p.id=?", (project_id,)).fetchone()
        )
        return _project(row) if row is not None else None

    async def list_projects(self, status: ProjectStatus | None = None) -> list[ProjectSummary]:
        sql = (
            _SUMMARY
            + (" WHERE p.status=?" if status is not None else "")
            + " ORDER BY p.updated_at DESC, p.id"
        )
        return [
            _project(row)
            for row in await self._call(
                lambda: self._conn.execute(sql, (status,) if status is not None else ()).fetchall()
            )
        ]

    async def patch_project(self, project_id: str, patch: ProjectPatch) -> ProjectSummary:
        if project_id == DEFAULT_PROJECT_ID and patch.status == "archived":
            raise ProjectConflictError("Default Workspace cannot be archived")
        fields = patch.model_dump(exclude_none=True)
        if patch.name is not None:
            fields.update(name_source="user_renamed", name_locked=True)

        def work(conn: sqlite3.Connection) -> ProjectSummary:
            require_project(conn, project_id)
            if fields:
                fields["updated_at"] = utcnow().isoformat()
                assignments = ", ".join(f"{field}=?" for field in fields)
                conn.execute(
                    f"UPDATE projects SET {assignments} WHERE id=?", (*fields.values(), project_id)
                )
            return _summary(conn, project_id)

        return await self._call_tx(work)

    async def link_project_source(self, project_id: str, source_id: str) -> ProjectSourceKind:
        def work(conn: sqlite3.Connection) -> ProjectSourceKind:
            require_project(conn, project_id, active=True)
            sources: tuple[tuple[str, ProjectSourceKind], ...] = (
                ("documents", "document"),
                ("datasets", "dataset"),
            )
            for table, kind in sources:
                if conn.execute(f"SELECT id FROM {table} WHERE id=?", (source_id,)).fetchone():
                    link_source(conn, project_id, source_id, kind)
                    return kind
            raise SourceNotFoundError("source not found")

        return await self._call_tx(work)

    async def unlink_project_source(self, project_id: str, source_id: str) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            require_project(conn, project_id, active=True)
            cur = conn.execute(
                "DELETE FROM project_sources WHERE project_id=? AND source_id=?",
                (project_id, source_id),
            )
            if cur.rowcount:
                conn.execute(
                    "UPDATE projects SET updated_at=? WHERE id=?",
                    (utcnow().isoformat(), project_id),
                )
            return cur.rowcount > 0

        return await self._call_tx(work)

    async def get_project_naming_inputs(self, project_id: str) -> tuple[Project, list[Run], bool]:
        def work() -> tuple[Project, list[Run], bool]:
            row = require_project(self._conn, project_id)
            runs = self._conn.execute(
                "SELECT * FROM runs WHERE project_id=? AND status='completed'"
                " ORDER BY updated_at, id LIMIT 3",
                (project_id,),
            ).fetchall()
            return _project(row), [row_to_run(run) for run in runs], bool(row["refinement_done"])

        return await self._call(work)

    async def apply_project_name(
        self, expected: Project, draft: ProjectNameDraft, *, refine: bool, run_ids: list[str]
    ) -> bool:
        before = _name_state(expected)

        def work(conn: sqlite3.Connection) -> bool:
            row = require_project(conn, expected.id)
            current = _project(row)
            if current.name_locked or current.status != "active" or _name_state(current) != before:
                return False
            if refine:
                if current.name_source != "auto_derived" or row["refinement_done"]:
                    return False
                if len(run_ids) != 3:
                    return False
            elif current.name_source != "default":
                return False
            tags = draft.domain_tags or current.domain_tags
            summary = draft.goal_summary or current.goal_summary
            now = utcnow().isoformat()
            conn.execute(
                "UPDATE projects SET name=?, name_source='auto_derived', goal_summary=?,"
                " domain_tags_json=?, updated_at=?, refinement_done=MAX(refinement_done, ?) WHERE id=?",
                (draft.name, summary, json.dumps(tags), now, refine, expected.id),
            )
            after = _name_state(_summary(conn, expected.id))
            if before != after:
                message = (
                    "Refined project name after three runs"
                    if refine
                    else "Named project from its first work"
                )
                conn.execute(
                    "INSERT INTO adaptations (id, project_id, kind, summary, target_id, before_json,"
                    " after_json, evidence_run_ids_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        new_id("adp"),
                        expected.id,
                        "project_rename",
                        message,
                        expected.id,
                        json.dumps(before),
                        json.dumps(after),
                        json.dumps(run_ids),
                        now,
                    ),
                )
            return True

        return await self._call_tx(work)

    async def list_project_renames(self, project_id: str) -> list[AdaptationRecord]:
        def work() -> list[AdaptationRecord]:
            require_project(self._conn, project_id)
            rows = self._conn.execute(
                "SELECT * FROM adaptations WHERE project_id=? AND kind='project_rename'"
                " ORDER BY created_at DESC, id",
                (project_id,),
            )
            return [read_adaptation(row) for row in rows]

        return await self._call(work)

    async def rollback_project_rename(
        self, adaptation_id: str, *, project_id: str | None = None
    ) -> AdaptationRecord | None:
        def work(conn: sqlite3.Connection) -> AdaptationRecord | None:
            row = conn.execute(
                "SELECT * FROM adaptations WHERE id=? AND kind='project_rename'", (adaptation_id,)
            ).fetchone()
            if row is None or (project_id is not None and row["project_id"] != project_id):
                return None
            adaptation = read_adaptation(row)
            project = _project(require_project(conn, adaptation.project_id, active=True))
            if (
                adaptation.status != "active"
                or project.name_locked
                or _name_state(project) != adaptation.after_json
            ):
                raise ProjectConflictError("automatic rename is no longer current")
            before = adaptation.before_json
            conn.execute(
                "UPDATE projects SET name=?, name_source=?, goal_summary=?, domain_tags_json=?,"
                " updated_at=? WHERE id=?",
                (
                    before["name"],
                    before["name_source"],
                    before["goal_summary"],
                    json.dumps(before["domain_tags"]),
                    utcnow().isoformat(),
                    project.id,
                ),
            )
            conn.execute("UPDATE adaptations SET status='rolled_back' WHERE id=?", (adaptation_id,))
            return adaptation.model_copy(update={"status": "rolled_back"})

        return await self._call_tx(work)

    async def get_project_state(self, project_id: str) -> tuple[str | None, StageMode]:
        def work() -> tuple[str | None, StageMode]:
            row = require_project(self._conn, project_id)
            raw_tid = row["last_active_thread_id"]
            active_tid: str | None = str(raw_tid) if raw_tid else None
            if active_tid is not None:
                found = self._conn.execute(
                    "SELECT id FROM threads WHERE id=? AND project_id=?",
                    (active_tid, project_id),
                ).fetchone()
                if found is None:
                    active_tid = None
            return active_tid, _stage_mode(row["last_stage_mode"])

        return await self._call(work)

    async def patch_project_state(
        self,
        project_id: str,
        *,
        active_thread_id: str | None = None,
        update_active_thread: bool = False,
        stage_mode: StageMode | None = None,
    ) -> tuple[str | None, StageMode]:
        def work(conn: sqlite3.Connection) -> tuple[str | None, StageMode]:
            row = require_project(conn, project_id)
            assignments: list[str] = []
            params: list[Any] = []
            next_tid: str | None = (
                str(row["last_active_thread_id"]) if row["last_active_thread_id"] else None
            )
            next_mode = _stage_mode(row["last_stage_mode"])

            if update_active_thread:
                if active_thread_id is not None:
                    found = conn.execute(
                        "SELECT id FROM threads WHERE id=? AND project_id=?",
                        (active_thread_id, project_id),
                    ).fetchone()
                    if found is None:
                        raise LookupError("thread not found")
                assignments.append("last_active_thread_id=?")
                params.append(active_thread_id)
                next_tid = active_thread_id

            if stage_mode is not None:
                assignments.append("last_stage_mode=?")
                params.append(stage_mode)
                next_mode = stage_mode

            if assignments:
                assignments.append("updated_at=?")
                params.append(utcnow().isoformat())
                params.append(project_id)
                conn.execute(
                    f"UPDATE projects SET {', '.join(assignments)} WHERE id=?",
                    tuple(params),
                )
            return next_tid, next_mode

        return await self._call_tx(work)
