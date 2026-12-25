"""SQLite persistence for built-in overrides and custom `research_packs`."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from omni_bi.models import utcnow
from omni_bi.plugins.packs import BUILTIN_PACKS, ResearchPack
from omni_bi.store.sqlite_base import SQLiteBase


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _row_to_pack(row: sqlite3.Row) -> ResearchPack:
    return ResearchPack(
        pack_id=str(row["pack_id"]),
        name=str(row["name"]),
        description=str(row["description"]),
        trigger_keywords=[str(k) for k in json.loads(str(row["trigger_keywords_json"]))],
        default_facets=[str(f) for f in json.loads(str(row["default_facets_json"]))],
        entity_types=[str(t) for t in json.loads(str(row["entity_types_json"]))],
        relation_types=[str(r) for r in json.loads(str(row["relation_types_json"]))],
        suggested_transforms=[str(t) for t in json.loads(str(row["suggested_transforms_json"]))],
        enabled=bool(row["enabled"]),
        is_builtin=bool(row["is_builtin"]),
    )


class PacksMixin(SQLiteBase):
    """Persist enabled toggles and custom `ResearchPack` blueprints in `research_packs`."""

    async def list_research_packs(self) -> list[ResearchPack]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM research_packs ORDER BY is_builtin DESC, name ASC"
            ).fetchall()
        )
        stored = {str(r["pack_id"]): _row_to_pack(r) for r in rows}
        merged: list[ResearchPack] = []
        seen: set[str] = set()
        for builtin in BUILTIN_PACKS:
            merged.append(stored.get(builtin.pack_id, builtin))
            seen.add(builtin.pack_id)
        custom = [p for pid, p in stored.items() if pid not in seen]
        custom.sort(key=lambda p: p.name.lower())
        return [*merged, *custom]

    async def get_research_pack(self, pack_id: str) -> ResearchPack | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM research_packs WHERE pack_id=?", (pack_id,)
            ).fetchone()
        )
        if row is not None:
            return _row_to_pack(row)
        return next((p for p in BUILTIN_PACKS if p.pack_id == pack_id), None)

    async def upsert_research_pack(self, pack: ResearchPack) -> ResearchPack:
        now = _iso(utcnow())

        def work(conn: sqlite3.Connection) -> ResearchPack:
            conn.execute(
                """INSERT INTO research_packs (
                    pack_id, name, description, trigger_keywords_json, default_facets_json,
                    entity_types_json, relation_types_json, suggested_transforms_json,
                    enabled, is_builtin, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(pack_id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    trigger_keywords_json=excluded.trigger_keywords_json,
                    default_facets_json=excluded.default_facets_json,
                    entity_types_json=excluded.entity_types_json,
                    relation_types_json=excluded.relation_types_json,
                    suggested_transforms_json=excluded.suggested_transforms_json,
                    enabled=excluded.enabled,
                    is_builtin=excluded.is_builtin,
                    updated_at=excluded.updated_at""",
                (
                    pack.pack_id,
                    pack.name,
                    pack.description,
                    json.dumps(pack.trigger_keywords),
                    json.dumps(pack.default_facets),
                    json.dumps(pack.entity_types),
                    json.dumps(pack.relation_types),
                    json.dumps(pack.suggested_transforms),
                    int(pack.enabled),
                    int(pack.is_builtin),
                    now,
                    now,
                ),
            )
            return pack

        return await self._call_tx(work)
