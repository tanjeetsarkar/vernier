"""SQLite persistence for runtime-installed `plugins` and `skills` (migration `0010`)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import cast

from omni_bi.plugins.skill_models import (
    PluginManifest,
    PluginRecord,
    PluginSourceType,
    PluginStatus,
    ScopeKind,
    SkillOrigin,
    SkillSpec,
    SkillStatus,
    TrustTier,
)
from omni_bi.store.sqlite_base import SQLiteBase


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt is not None else None


def _parse_dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


def _row_to_plugin(row: sqlite3.Row) -> PluginRecord:
    manifest = PluginManifest.model_validate(json.loads(str(row["manifest_json"])))
    created_at = _parse_dt(str(row["created_at"]))
    updated_at = _parse_dt(str(row["updated_at"]))
    assert created_at is not None and updated_at is not None
    return PluginRecord(
        plugin_id=str(row["plugin_id"]),
        display_name=str(row["display_name"]),
        source_type=cast(PluginSourceType, str(row["source_type"])),
        source_uri=str(row["source_uri"]) if row["source_uri"] is not None else None,
        active_version=str(row["active_version"]),
        active_sha256=str(row["active_sha256"]),
        trust_tier=cast(TrustTier, str(row["trust_tier"])),
        status=cast(PluginStatus, str(row["status"])),
        scope=cast(ScopeKind, str(row["scope"])),
        project_id=str(row["project_id"]) if row["project_id"] is not None else None,
        manifest=manifest,
        approved_by=str(row["approved_by"]) if row["approved_by"] is not None else None,
        approved_at=_parse_dt(str(row["approved_at"])) if row["approved_at"] is not None else None,
        created_at=created_at,
        updated_at=updated_at,
    )


def _row_to_skill(row: sqlite3.Row) -> SkillSpec:
    return SkillSpec(
        skill_id=str(row["skill_id"]),
        plugin_id=str(row["plugin_id"]),
        name=str(row["name"]),
        description=str(row["description"]),
        version=str(row["version"]),
        bundle_sha256=str(row["bundle_sha256"]),
        allowed_tools=[str(t) for t in json.loads(str(row["allowed_tools_json"]))],
        has_scripts=bool(row["has_scripts"]),
        has_hooks=bool(row["has_hooks"]),
        origin=cast(SkillOrigin, str(row["origin"])),
        status=cast(SkillStatus, str(row["status"])),
        scope=cast(ScopeKind, str(row["scope"])),
        project_id=str(row["project_id"]) if row["project_id"] is not None else None,
        skill_md=str(row["skill_md"]),
        resources=[str(r) for r in json.loads(str(row["resources_json"]))],
    )


class SkillsMixin(SQLiteBase):
    """CRUD and atomic skill replacement for `plugins` and `skills` tables."""

    async def upsert_plugin(
        self, record: PluginRecord, skills: list[SkillSpec] | None = None
    ) -> PluginRecord:
        manifest_json = record.manifest.model_dump_json()
        created = _iso(record.created_at) or datetime.now(UTC).isoformat()
        updated = _iso(record.updated_at) or created
        approved_at = _iso(record.approved_at)

        def work(conn: sqlite3.Connection) -> PluginRecord:
            conn.execute(
                """INSERT INTO plugins (
                    plugin_id, display_name, source_type, source_uri, active_version,
                    active_sha256, trust_tier, status, scope, project_id, manifest_json,
                    approved_by, approved_at, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    source_type=excluded.source_type,
                    source_uri=excluded.source_uri,
                    active_version=excluded.active_version,
                    active_sha256=excluded.active_sha256,
                    trust_tier=excluded.trust_tier,
                    status=excluded.status,
                    scope=excluded.scope,
                    project_id=excluded.project_id,
                    manifest_json=excluded.manifest_json,
                    approved_by=excluded.approved_by,
                    approved_at=excluded.approved_at,
                    updated_at=excluded.updated_at""",
                (
                    record.plugin_id,
                    record.display_name,
                    record.source_type,
                    record.source_uri,
                    record.active_version,
                    record.active_sha256,
                    record.trust_tier,
                    record.status,
                    record.scope,
                    record.project_id,
                    manifest_json,
                    record.approved_by,
                    approved_at,
                    created,
                    updated,
                ),
            )
            if skills is not None:
                conn.execute("DELETE FROM skills WHERE plugin_id=?", (record.plugin_id,))
                for skill in skills:
                    conn.execute(
                        """INSERT INTO skills (
                            skill_id, plugin_id, name, description, version, bundle_sha256,
                            allowed_tools_json, has_scripts, has_hooks, origin, status,
                            scope, project_id, skill_md, resources_json, created_at, updated_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            skill.skill_id,
                            record.plugin_id,
                            skill.name,
                            skill.description,
                            skill.version,
                            skill.bundle_sha256,
                            json.dumps(skill.allowed_tools),
                            int(skill.has_scripts),
                            int(skill.has_hooks),
                            skill.origin,
                            skill.status,
                            skill.scope,
                            skill.project_id,
                            skill.skill_md,
                            json.dumps(skill.resources),
                            created,
                            updated,
                        ),
                    )
            return record

        return await self._call_tx(work)

    async def get_plugin(self, plugin_id: str) -> PluginRecord | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM plugins WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
        )
        return _row_to_plugin(row) if row is not None else None

    async def list_plugins(
        self,
        *,
        scope: ScopeKind | None = None,
        project_id: str | None = None,
        status: PluginStatus | None = None,
    ) -> list[PluginRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if scope is not None:
            clauses.append("scope=?")
            params.append(scope)
        if project_id is not None:
            clauses.append("(scope='global' OR project_id=?)")
            params.append(project_id)
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM plugins{where} ORDER BY plugin_id ASC", tuple(params)
            ).fetchall()
        )
        return [_row_to_plugin(r) for r in rows]

    async def update_plugin_status(
        self,
        plugin_id: str,
        status: PluginStatus,
        *,
        skill_status: SkillStatus | None = None,
        approved_by: str | None = None,
        approved_at: datetime | None = None,
    ) -> PluginRecord | None:
        now = datetime.now(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> PluginRecord | None:
            existing = conn.execute(
                "SELECT * FROM plugins WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            if existing is None:
                return None
            sets = ["status=?", "updated_at=?"]
            params: list[object] = [status, now]
            if approved_by is not None:
                sets.append("approved_by=?")
                params.append(approved_by)
            if approved_at is not None:
                sets.append("approved_at=?")
                params.append(_iso(approved_at))
            params.append(plugin_id)
            conn.execute(
                f"UPDATE plugins SET {', '.join(sets)} WHERE plugin_id=?", tuple(params)
            )
            if skill_status is not None:
                conn.execute(
                    "UPDATE skills SET status=?, updated_at=? WHERE plugin_id=?",
                    (skill_status, now, plugin_id),
                )
            updated = conn.execute(
                "SELECT * FROM plugins WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            return _row_to_plugin(updated) if updated is not None else None

        return await self._call_tx(work)

    async def delete_plugin(self, plugin_id: str) -> bool:
        def work(conn: sqlite3.Connection) -> bool:
            conn.execute("DELETE FROM skills WHERE plugin_id=?", (plugin_id,))
            cur = conn.execute("DELETE FROM plugins WHERE plugin_id=?", (plugin_id,))
            return cur.rowcount > 0

        return await self._call_tx(work)

    async def list_skills(
        self,
        *,
        project_id: str | None = None,
        status: SkillStatus | None = None,
        plugin_id: str | None = None,
    ) -> list[SkillSpec]:
        clauses: list[str] = []
        params: list[object] = []
        if project_id is not None:
            clauses.append("(scope='global' OR project_id=?)")
            params.append(project_id)
        if status is not None:
            clauses.append("status=?")
            params.append(status)
        if plugin_id is not None:
            clauses.append("plugin_id=?")
            params.append(plugin_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM skills{where} ORDER BY skill_id ASC", tuple(params)
            ).fetchall()
        )
        return [_row_to_skill(r) for r in rows]

    async def get_skill(
        self, skill_id: str, *, project_id: str | None = None
    ) -> SkillSpec | None:
        if project_id is None:
            row = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM skills WHERE skill_id=?", (skill_id,)
                ).fetchone()
            )
        else:
            row = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM skills WHERE skill_id=? AND (scope='global' OR project_id=?)",
                    (skill_id, project_id),
                ).fetchone()
            )
        return _row_to_skill(row) if row is not None else None
