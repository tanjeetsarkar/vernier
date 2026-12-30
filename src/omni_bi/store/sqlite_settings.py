"""SQLite persistence for `runtime_settings`, `llm_providers`, and user `agent_memory`."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omni_bi.models import utcnow

if TYPE_CHECKING:
    from omni_bi.store.sqlite_base import SQLiteBase
else:
    SQLiteBase = object


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return raw


def _parse_dt(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(raw))


def _row_to_provider(row: sqlite3.Row) -> dict[str, Any]:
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
        "updated_at": _parse_dt(row["updated_at"]),
    }


def _row_to_memory(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "memory_id": str(row["memory_id"]),
        "scope": str(row["scope"]),
        "owner_id": str(row["owner_id"]),
        "content": str(row["content"]),
        "char_limit": int(row["char_limit"]),
        "version": int(row["version"]),
        "updated_by": str(row["updated_by"]),
        "updated_at": _parse_dt(row["updated_at"]),
    }


class SettingsMixin(SQLiteBase):
    """CRUD for v2.1 DB-backed runtime settings, encrypted LLM providers, and `agent_memory`."""

    async def get_runtime_settings(self, scope: str, category: str) -> dict[str, Any]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT key, value_json FROM runtime_settings WHERE scope=? AND category=?",
                (scope, category),
            ).fetchall()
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
        now = utcnow().astimezone(UTC).isoformat()

        def work(conn: sqlite3.Connection) -> None:
            for key, value in values.items():
                conn.execute(
                    """INSERT INTO runtime_settings
                    (scope, category, key, value_json, updated_by, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (scope, category, key) DO UPDATE SET
                        value_json=excluded.value_json,
                        updated_by=excluded.updated_by,
                        updated_at=excluded.updated_at""",
                    (scope, category, str(key), json.dumps(value), updated_by, now),
                )

        await self._call_tx(work)

    async def list_llm_providers(self) -> list[dict[str, Any]]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM llm_providers ORDER BY provider_id ASC"
            ).fetchall()
        )
        return [_row_to_provider(r) for r in rows]

    async def get_llm_provider(self, provider_id: str) -> dict[str, Any] | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM llm_providers WHERE provider_id=?", (provider_id,)
            ).fetchone()
        )
        return _row_to_provider(row) if row is not None else None

    async def upsert_llm_provider(self, row: dict[str, Any]) -> dict[str, Any]:
        now = row.get("updated_at")
        ts = (
            now.astimezone(UTC).isoformat()
            if isinstance(now, datetime)
            else utcnow().astimezone(UTC).isoformat()
        )

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            conn.execute(
                """INSERT INTO llm_providers
                (provider_id, display_name, kind, base_url, encrypted_api_key,
                 models_json, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (provider_id) DO UPDATE SET
                    display_name=excluded.display_name,
                    kind=excluded.kind,
                    base_url=excluded.base_url,
                    encrypted_api_key=excluded.encrypted_api_key,
                    models_json=excluded.models_json,
                    enabled=excluded.enabled,
                    updated_at=excluded.updated_at""",
                (
                    str(row["provider_id"]),
                    str(row["display_name"]),
                    str(row["kind"]),
                    row.get("base_url"),
                    row.get("encrypted_api_key"),
                    json.dumps(list(row.get("models", []))),
                    1 if row.get("enabled", True) else 0,
                    ts,
                ),
            )
            saved = conn.execute(
                "SELECT * FROM llm_providers WHERE provider_id=?", (str(row["provider_id"]),)
            ).fetchone()
            assert saved is not None
            return _row_to_provider(saved)

        return await self._call_tx(work)

    async def delete_llm_provider(self, provider_id: str) -> bool:
        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "DELETE FROM llm_providers WHERE provider_id=?", (provider_id,)
            ).rowcount

        return (await self._call_tx(work)) == 1

    async def get_agent_memory(self, scope: str, owner_id: str) -> dict[str, Any] | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM agent_memory WHERE scope=? AND owner_id=?",
                (scope, owner_id),
            ).fetchone()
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
        now = utcnow().astimezone(UTC).isoformat()
        prefix = "mem_prj_" if scope == "project" else "mem_usr_"
        memory_id = f"{prefix}{owner_id}"

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            conn.execute(
                """INSERT INTO agent_memory
                (memory_id, scope, owner_id, content, char_limit, version, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT (scope, owner_id) DO UPDATE SET
                    content=excluded.content,
                    char_limit=excluded.char_limit,
                    version=agent_memory.version + 1,
                    updated_by=excluded.updated_by,
                    updated_at=excluded.updated_at""",
                (memory_id, scope, owner_id, content, int(char_limit), updated_by, now),
            )
            row = conn.execute(
                "SELECT * FROM agent_memory WHERE scope=? AND owner_id=?",
                (scope, owner_id),
            ).fetchone()
            assert row is not None
            return _row_to_memory(row)

        return await self._call_tx(work)
