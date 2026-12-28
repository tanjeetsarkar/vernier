"""PostgreSQL persistence for runtime-installed `plugins` and `skills` (migration `0010`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

import asyncpg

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
from omni_bi.store.postgres_base import PostgresBase, parse_dt, parse_dt_req, row_count


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


def _row_to_plugin(row: asyncpg.Record) -> PluginRecord:
    manifest_data = _parse_json(row["manifest_json"], {})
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
        manifest=PluginManifest.model_validate(manifest_data),
        approved_by=str(row["approved_by"]) if row["approved_by"] is not None else None,
        approved_at=parse_dt(row["approved_at"]),
        created_at=parse_dt_req(row["created_at"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _row_to_skill(row: asyncpg.Record) -> SkillSpec:
    return SkillSpec(
        skill_id=str(row["skill_id"]),
        plugin_id=str(row["plugin_id"]),
        name=str(row["name"]),
        description=str(row["description"]),
        version=str(row["version"]),
        bundle_sha256=str(row["bundle_sha256"]),
        allowed_tools=[str(t) for t in _parse_json(row["allowed_tools_json"], [])],
        has_scripts=bool(row["has_scripts"]),
        has_hooks=bool(row["has_hooks"]),
        origin=cast(SkillOrigin, str(row["origin"])),
        status=cast(SkillStatus, str(row["status"])),
        scope=cast(ScopeKind, str(row["scope"])),
        project_id=str(row["project_id"]) if row["project_id"] is not None else None,
        skill_md=str(row["skill_md"]),
        resources=[str(r) for r in _parse_json(row["resources_json"], [])],
    )


class PostgresSkillsMixin(PostgresBase):
    """CRUD and atomic skill replacement for PostgreSQL `plugins` and `skills` tables."""

    async def upsert_plugin(
        self, record: PluginRecord, skills: list[SkillSpec] | None = None
    ) -> PluginRecord:
        manifest_json = record.manifest.model_dump_json()
        created = record.created_at.astimezone(UTC)
        updated = record.updated_at.astimezone(UTC)
        approved_at = record.approved_at.astimezone(UTC) if record.approved_at else None

        async with self._tx() as conn:
            await conn.execute(
                """INSERT INTO plugins (
                    plugin_id, display_name, source_type, source_uri, active_version,
                    active_sha256, trust_tier, status, scope, project_id, manifest_json,
                    approved_by, approved_at, created_at, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12,$13,$14,$15)
                ON CONFLICT(plugin_id) DO UPDATE SET
                    display_name=EXCLUDED.display_name,
                    source_type=EXCLUDED.source_type,
                    source_uri=EXCLUDED.source_uri,
                    active_version=EXCLUDED.active_version,
                    active_sha256=EXCLUDED.active_sha256,
                    trust_tier=EXCLUDED.trust_tier,
                    status=EXCLUDED.status,
                    scope=EXCLUDED.scope,
                    project_id=EXCLUDED.project_id,
                    manifest_json=EXCLUDED.manifest_json,
                    approved_by=EXCLUDED.approved_by,
                    approved_at=EXCLUDED.approved_at,
                    updated_at=EXCLUDED.updated_at""",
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
            )
            if skills is not None:
                await conn.execute("DELETE FROM skills WHERE plugin_id=$1", record.plugin_id)
                for skill in skills:
                    await conn.execute(
                        """INSERT INTO skills (
                            skill_id, plugin_id, name, description, version, bundle_sha256,
                            allowed_tools_json, has_scripts, has_hooks, origin, status,
                            scope, project_id, skill_md, resources_json, created_at, updated_at
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10,$11,$12,$13,$14,$15::jsonb,$16,$17)""",
                        skill.skill_id,
                        record.plugin_id,
                        skill.name,
                        skill.description,
                        skill.version,
                        skill.bundle_sha256,
                        json.dumps(skill.allowed_tools),
                        bool(skill.has_scripts),
                        bool(skill.has_hooks),
                        skill.origin,
                        skill.status,
                        skill.scope,
                        skill.project_id,
                        skill.skill_md,
                        json.dumps(skill.resources),
                        created,
                        updated,
                    )
        return record

    async def get_plugin(self, plugin_id: str) -> PluginRecord | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM plugins WHERE plugin_id=$1", plugin_id)
        return _row_to_plugin(row) if row is not None else None

    async def list_plugins(
        self,
        *,
        scope: ScopeKind | None = None,
        project_id: str | None = None,
        status: PluginStatus | None = None,
    ) -> list[PluginRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope is not None:
            params.append(scope)
            clauses.append(f"scope=${len(params)}")
        if project_id is not None:
            params.append(project_id)
            clauses.append(f"(scope='global' OR project_id=${len(params)})")
        if status is not None:
            params.append(status)
            clauses.append(f"status=${len(params)}")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM plugins{where} ORDER BY plugin_id ASC", *params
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
        now = datetime.now(UTC)
        async with self._tx() as conn:
            existing = await conn.fetchrow(
                "SELECT plugin_id FROM plugins WHERE plugin_id=$1", plugin_id
            )
            if existing is None:
                return None
            sets = ["status=$1", "updated_at=$2"]
            params: list[Any] = [status, now]
            if approved_by is not None:
                params.append(approved_by)
                sets.append(f"approved_by=${len(params)}")
            if approved_at is not None:
                params.append(approved_at.astimezone(UTC))
                sets.append(f"approved_at=${len(params)}")
            params.append(plugin_id)
            row = await conn.fetchrow(
                f"UPDATE plugins SET {', '.join(sets)} WHERE plugin_id=${len(params)} RETURNING *",
                *params,
            )
            if skill_status is not None:
                await conn.execute(
                    "UPDATE skills SET status=$1, updated_at=$2 WHERE plugin_id=$3",
                    skill_status,
                    now,
                    plugin_id,
                )
        return _row_to_plugin(row) if row is not None else None

    async def delete_plugin(self, plugin_id: str) -> bool:
        async with self._tx() as conn:
            await conn.execute("DELETE FROM skills WHERE plugin_id=$1", plugin_id)
            tag = await conn.execute("DELETE FROM plugins WHERE plugin_id=$1", plugin_id)
        return row_count(tag) > 0

    async def list_skills(
        self,
        *,
        project_id: str | None = None,
        status: SkillStatus | None = None,
        plugin_id: str | None = None,
    ) -> list[SkillSpec]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_id is not None:
            params.append(project_id)
            clauses.append(f"(scope='global' OR project_id=${len(params)})")
        if status is not None:
            params.append(status)
            clauses.append(f"status=${len(params)}")
        if plugin_id is not None:
            params.append(plugin_id)
            clauses.append(f"plugin_id=${len(params)}")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM skills{where} ORDER BY skill_id ASC", *params
            )
        return [_row_to_skill(r) for r in rows]

    async def get_skill(
        self, skill_id: str, *, project_id: str | None = None
    ) -> SkillSpec | None:
        async with self._acquire() as conn:
            if project_id is None:
                row = await conn.fetchrow("SELECT * FROM skills WHERE skill_id=$1", skill_id)
            else:
                row = await conn.fetchrow(
                    "SELECT * FROM skills WHERE skill_id=$1 AND (scope='global' OR project_id=$2)",
                    skill_id,
                    project_id,
                )
        return _row_to_skill(row) if row is not None else None
