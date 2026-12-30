"""PostgreSQL persistence for `runtime_settings`, `llm_providers`, and user `agent_memory`."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import asyncpg

from omni_bi.models import utcnow
from omni_bi.store.postgres_base import PostgresBase, parse_dt_req, row_count


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return raw


def _row_to_provider(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "provider_id": str(row["provider_id"]),
        "display_name": str(row["display_name"]),
        "kind": str(row["kind"]),
        "base_url": str(row["base_url"]) if row["base_url"] is not None else None,
        "encrypted_api_key": (
            str(row["encrypted_api_key"]) if row["encrypted_api_key"] is not None else None
        ),
        "models": list(_parse_json(row["models_json"], [])),
        "enabled": bool(row["enabled"]),
        "updated_at": parse_dt_req(row["updated_at"]),
    }


def _row_to_memory(row: asyncpg.Record) -> dict[str, Any]:
    return {
        "memory_id": str(row["memory_id"]),
        "scope": str(row["scope"]),
        "owner_id": str(row["owner_id"]),
        "content": str(row["content"]),
        "char_limit": int(row["char_limit"]),
        "version": int(row["version"]),
        "updated_by": str(row["updated_by"]),
        "updated_at": parse_dt_req(row["updated_at"]),
    }


class PostgresSettingsMixin(PostgresBase):
    """CRUD for v2.1 DB-backed runtime settings, encrypted LLM providers, and `agent_memory`."""

    async def get_runtime_settings(self, scope: str, category: str) -> dict[str, Any]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT key, value_json FROM runtime_settings WHERE scope=$1 AND category=$2",
                scope,
                category,
            )
        return {str(r["key"]): _parse_json(r["value_json"], None) for r in rows}

    async def upsert_runtime_settings(
        self,
        scope: str,
        category: str,
        values: dict[str, Any],
        *,
        updated_by: str | None = None,
    ) -> None:
        if not values:
            return
        now = utcnow().astimezone(UTC)
        async with self._tx() as conn:
            for key, value in values.items():
                await conn.execute(
                    """INSERT INTO runtime_settings
                    (scope, category, key, value_json, updated_by, updated_at)
                    VALUES ($1, $2, $3, $4::jsonb, $5, $6)
                    ON CONFLICT (scope, category, key) DO UPDATE SET
                        value_json=EXCLUDED.value_json,
                        updated_by=EXCLUDED.updated_by,
                        updated_at=EXCLUDED.updated_at""",
                    scope,
                    category,
                    str(key),
                    json.dumps(value),
                    updated_by,
                    now,
                )

    async def list_llm_providers(self) -> list[dict[str, Any]]:
        async with self._acquire() as conn:
            rows = await conn.fetch("SELECT * FROM llm_providers ORDER BY provider_id ASC")
        return [_row_to_provider(r) for r in rows]

    async def get_llm_provider(self, provider_id: str) -> dict[str, Any] | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM llm_providers WHERE provider_id=$1", provider_id
            )
        return _row_to_provider(row) if row is not None else None

    async def upsert_llm_provider(self, row: dict[str, Any]) -> dict[str, Any]:
        now = row.get("updated_at") or utcnow().astimezone(UTC)
        ts = now.astimezone(UTC) if isinstance(now, datetime) else utcnow().astimezone(UTC)
        async with self._acquire() as conn:
            saved = await conn.fetchrow(
                """INSERT INTO llm_providers
                (provider_id, display_name, kind, base_url, encrypted_api_key,
                 models_json, enabled, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)
                ON CONFLICT (provider_id) DO UPDATE SET
                    display_name=EXCLUDED.display_name,
                    kind=EXCLUDED.kind,
                    base_url=EXCLUDED.base_url,
                    encrypted_api_key=EXCLUDED.encrypted_api_key,
                    models_json=EXCLUDED.models_json,
                    enabled=EXCLUDED.enabled,
                    updated_at=EXCLUDED.updated_at
                RETURNING *""",
                str(row["provider_id"]),
                str(row["display_name"]),
                str(row["kind"]),
                row.get("base_url"),
                row.get("encrypted_api_key"),
                json.dumps(list(row.get("models", []))),
                bool(row.get("enabled", True)),
                ts,
            )
        assert saved is not None
        return _row_to_provider(saved)

    async def delete_llm_provider(self, provider_id: str) -> bool:
        async with self._acquire() as conn:
            tag = await conn.execute(
                "DELETE FROM llm_providers WHERE provider_id=$1", provider_id
            )
        return row_count(tag) == 1

    async def get_agent_memory(self, scope: str, owner_id: str) -> dict[str, Any] | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM agent_memory WHERE scope=$1 AND owner_id=$2",
                scope,
                owner_id,
            )
        return _row_to_memory(row) if row is not None else None

    async def upsert_agent_memory(
        self,
        scope: str,
        owner_id: str,
        content: str,
        *,
        char_limit: int,
        updated_by: str,
    ) -> dict[str, Any]:
        now = utcnow().astimezone(UTC)
        prefix = "mem_prj_" if scope == "project" else "mem_usr_"
        memory_id = f"{prefix}{owner_id}"
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO agent_memory
                (memory_id, scope, owner_id, content, char_limit, version, updated_by, updated_at)
                VALUES ($1, $2, $3, $4, $5, 1, $6, $7)
                ON CONFLICT (scope, owner_id) DO UPDATE SET
                    content=EXCLUDED.content,
                    char_limit=EXCLUDED.char_limit,
                    version=agent_memory.version + 1,
                    updated_by=EXCLUDED.updated_by,
                    updated_at=EXCLUDED.updated_at
                RETURNING *""",
                memory_id,
                scope,
                owner_id,
                content,
                int(char_limit),
                updated_by,
                now,
            )
        assert row is not None
        return _row_to_memory(row)
