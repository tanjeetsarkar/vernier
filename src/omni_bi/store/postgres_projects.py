"""PostgreSQL project lifecycle, shared source links, and reversible automatic renames."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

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
from omni_bi.store.postgres_base import (
    PostgresBase,
    pg_link_source,
    pg_require_project,
    row_count,
)
from omni_bi.store.postgres_runs import pg_row_to_run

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


def _project(row: asyncpg.Record) -> ProjectSummary:
    fields = dict(row)
    fields["domain_tags"] = json.loads(fields.pop("domain_tags_json"))
    return ProjectSummary.model_validate(fields)


def pg_read_adaptation(row: asyncpg.Record) -> AdaptationRecord:
    fields = dict(row)
    fields["before_json"] = json.loads(fields["before_json"])
    fields["after_json"] = json.loads(fields["after_json"])
    fields["evidence_run_ids"] = json.loads(fields.pop("evidence_run_ids_json"))
    return AdaptationRecord.model_validate(fields)


def _name_state(project: Project) -> dict[str, Any]:
    return project.model_dump(include=_NAMING_FIELDS)


async def _summary(conn: asyncpg.Connection, project_id: str) -> ProjectSummary:
    row = await conn.fetchrow(f"{_SUMMARY} WHERE p.id=$1", project_id)
    assert row is not None
    return _project(row)


class PostgresProjectMixin(PostgresBase):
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
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO projects (id, name, name_locked, name_source, created_at, updated_at)"
                " VALUES ($1,$2,$3,$4,$5,$6)",
                project.id,
                project.name,
                int(project.name_locked),
                project.name_source,
                now.isoformat(),
                now.isoformat(),
            )
        return project

    async def get_project(self, project_id: str) -> ProjectSummary | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(f"{_SUMMARY} WHERE p.id=$1", project_id)
        return _project(row) if row is not None else None

    async def list_projects(self, status: ProjectStatus | None = None) -> list[ProjectSummary]:
        async with self._acquire() as conn:
            if status is not None:
                rows = await conn.fetch(
                    f"{_SUMMARY} WHERE p.status=$1 ORDER BY p.updated_at DESC, p.id", status
                )
            else:
                rows = await conn.fetch(f"{_SUMMARY} ORDER BY p.updated_at DESC, p.id")
        return [_project(r) for r in rows]

    async def patch_project(self, project_id: str, patch: ProjectPatch) -> ProjectSummary:
        if project_id == DEFAULT_PROJECT_ID and patch.status == "archived":
            raise ProjectConflictError("Default Workspace cannot be archived")
        fields = patch.model_dump(exclude_none=True)
        if patch.name is not None:
            fields.update(name_source="user_renamed", name_locked=True)
        async with self._tx() as conn:
            await pg_require_project(conn, project_id)
            if fields:
                cols: dict[str, Any] = {}
                for k, v in fields.items():
                    if k in {"name_locked", "include_global_knowledge", "refinement_done"}:
                        cols[k] = int(bool(v))
                    else:
                        cols[k] = v
                cols["updated_at"] = utcnow().isoformat()
                keys = list(cols.keys())
                assignments = ", ".join(f"{k}=${i + 1}" for i, k in enumerate(keys))
                await conn.execute(
                    f"UPDATE projects SET {assignments} WHERE id=${len(keys) + 1}",
                    *(cols[k] for k in keys),
                    project_id,
                )
            return await _summary(conn, project_id)

    async def link_project_source(self, project_id: str, source_id: str) -> ProjectSourceKind:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            for table, kind in (("documents", "document"), ("datasets", "dataset")):
                found = await conn.fetchval(f"SELECT id FROM {table} WHERE id=$1", source_id)
                if found is not None:
                    await pg_link_source(conn, project_id, source_id, kind)  # type: ignore[arg-type]
                    return kind  # type: ignore[return-value]
            raise SourceNotFoundError("source not found")

    async def unlink_project_source(self, project_id: str, source_id: str) -> bool:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            tag = await conn.execute(
                "DELETE FROM project_sources WHERE project_id=$1 AND source_id=$2",
                project_id,
                source_id,
            )
            deleted = row_count(tag) > 0
            if deleted:
                await conn.execute(
                    "UPDATE projects SET updated_at=$1 WHERE id=$2",
                    utcnow().isoformat(),
                    project_id,
                )
            return deleted

    async def get_project_naming_inputs(self, project_id: str) -> tuple[Project, list[Run], bool]:
        async with self._acquire() as conn:
            row = await pg_require_project(conn, project_id)
            runs = await conn.fetch(
                "SELECT * FROM runs WHERE project_id=$1 AND status='completed'"
                " ORDER BY updated_at, id LIMIT 3",
                project_id,
            )
        return _project(row), [pg_row_to_run(r) for r in runs], bool(row["refinement_done"])

    async def apply_project_name(
        self, expected: Project, draft: ProjectNameDraft, *, refine: bool, run_ids: list[str]
    ) -> bool:
        before = _name_state(expected)
        async with self._tx() as conn:
            row = await pg_require_project(conn, expected.id)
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
            await conn.execute(
                "UPDATE projects SET name=$1, name_source='auto_derived', goal_summary=$2,"
                " domain_tags_json=$3, updated_at=$4,"
                " refinement_done=GREATEST(refinement_done, $5) WHERE id=$6",
                draft.name,
                summary,
                json.dumps(tags),
                now,
                int(refine),
                expected.id,
            )
            after = _name_state(await _summary(conn, expected.id))
            if before != after:
                message = (
                    "Refined project name after three runs"
                    if refine
                    else "Named project from its first work"
                )
                await conn.execute(
                    "INSERT INTO adaptations (id, project_id, kind, summary, target_id, before_json,"
                    " after_json, evidence_run_ids_json, created_at)"
                    " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                    new_id("adp"),
                    expected.id,
                    "project_rename",
                    message,
                    expected.id,
                    json.dumps(before),
                    json.dumps(after),
                    json.dumps(run_ids),
                    now,
                )
            return True

    async def list_project_renames(self, project_id: str) -> list[AdaptationRecord]:
        async with self._acquire() as conn:
            await pg_require_project(conn, project_id)
            rows = await conn.fetch(
                "SELECT * FROM adaptations WHERE project_id=$1 AND kind='project_rename'"
                " ORDER BY created_at DESC, id",
                project_id,
            )
        return [pg_read_adaptation(r) for r in rows]

    async def rollback_project_rename(
        self, adaptation_id: str, *, project_id: str | None = None
    ) -> AdaptationRecord | None:
        async with self._tx() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM adaptations WHERE id=$1 AND kind='project_rename'", adaptation_id
            )
            if row is None or (project_id is not None and row["project_id"] != project_id):
                return None
            adaptation = pg_read_adaptation(row)
            project = _project(await pg_require_project(conn, adaptation.project_id, active=True))
            if (
                adaptation.status != "active"
                or project.name_locked
                or _name_state(project) != adaptation.after_json
            ):
                raise ProjectConflictError("automatic rename is no longer current")
            before = adaptation.before_json
            await conn.execute(
                "UPDATE projects SET name=$1, name_source=$2, goal_summary=$3,"
                " domain_tags_json=$4, updated_at=$5 WHERE id=$6",
                before["name"],
                before["name_source"],
                before["goal_summary"],
                json.dumps(before["domain_tags"]),
                utcnow().isoformat(),
                project.id,
            )
            await conn.execute(
                "UPDATE adaptations SET status='rolled_back' WHERE id=$1", adaptation_id
            )
            return adaptation.model_copy(update={"status": "rolled_back"})

    async def get_project_state(self, project_id: str) -> tuple[str | None, StageMode]:
        async with self._acquire() as conn:
            row = await pg_require_project(conn, project_id)
            raw_tid = row["last_active_thread_id"]
            active_tid: str | None = str(raw_tid) if raw_tid else None
            if active_tid is not None:
                found = await conn.fetchval(
                    "SELECT id FROM threads WHERE id=$1 AND project_id=$2",
                    active_tid,
                    project_id,
                )
                if found is None:
                    active_tid = None
        return active_tid, _stage_mode(row["last_stage_mode"])

    async def patch_project_state(
        self,
        project_id: str,
        *,
        active_thread_id: str | None = None,
        update_active_thread: bool = False,
        stage_mode: StageMode | None = None,
    ) -> tuple[str | None, StageMode]:
        async with self._tx() as conn:
            row = await pg_require_project(conn, project_id)
            assignments: list[str] = []
            params: list[Any] = []
            next_tid: str | None = (
                str(row["last_active_thread_id"]) if row["last_active_thread_id"] else None
            )
            next_mode = _stage_mode(row["last_stage_mode"])

            if update_active_thread:
                if active_thread_id is not None:
                    found = await conn.fetchval(
                        "SELECT id FROM threads WHERE id=$1 AND project_id=$2",
                        active_thread_id,
                        project_id,
                    )
                    if found is None:
                        raise LookupError("thread not found")
                params.append(active_thread_id)
                assignments.append(f"last_active_thread_id=${len(params)}")
                next_tid = active_thread_id

            if stage_mode is not None:
                params.append(stage_mode)
                assignments.append(f"last_stage_mode=${len(params)}")
                next_mode = stage_mode

            if assignments:
                params.append(utcnow().isoformat())
                assignments.append(f"updated_at=${len(params)}")
                params.append(project_id)
                await conn.execute(
                    f"UPDATE projects SET {', '.join(assignments)} WHERE id=${len(params)}",
                    *params,
                )
            return next_tid, next_mode
