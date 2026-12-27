"""PostgreSQL persistence for built-in overrides and custom `research_packs`."""

from __future__ import annotations

import json

import asyncpg

from omni_bi.models import utcnow
from omni_bi.plugins.packs import BUILTIN_PACKS, ResearchPack
from omni_bi.store.postgres_base import PostgresBase


def _row_to_pack(row: asyncpg.Record) -> ResearchPack:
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


class PostgresPacksMixin(PostgresBase):
    async def list_research_packs(self) -> list[ResearchPack]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM research_packs ORDER BY is_builtin DESC, name ASC"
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
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM research_packs WHERE pack_id=$1", pack_id)
        if row is not None:
            return _row_to_pack(row)
        return next((p for p in BUILTIN_PACKS if p.pack_id == pack_id), None)

    async def upsert_research_pack(self, pack: ResearchPack) -> ResearchPack:
        now = utcnow().isoformat()
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO research_packs (
                    pack_id, name, description, trigger_keywords_json, default_facets_json,
                    entity_types_json, relation_types_json, suggested_transforms_json,
                    enabled, is_builtin, created_at, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                ON CONFLICT(pack_id) DO UPDATE SET
                    name=EXCLUDED.name,
                    description=EXCLUDED.description,
                    trigger_keywords_json=EXCLUDED.trigger_keywords_json,
                    default_facets_json=EXCLUDED.default_facets_json,
                    entity_types_json=EXCLUDED.entity_types_json,
                    relation_types_json=EXCLUDED.relation_types_json,
                    suggested_transforms_json=EXCLUDED.suggested_transforms_json,
                    enabled=EXCLUDED.enabled,
                    is_builtin=EXCLUDED.is_builtin,
                    updated_at=EXCLUDED.updated_at""",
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
            )
        return pack
