"""Auto-digest persistence: one `SourceDigest` per dataset/document (regenerated on re-ingest)."""

from __future__ import annotations

from omni_bi.models import SourceDigest
from omni_bi.store.sqlite_base import SQLiteBase


class DigestMixin(SQLiteBase):
    async def upsert_digest(self, digest: SourceDigest) -> None:
        await self._call(
            lambda: self._conn.execute(
                "INSERT INTO source_digests VALUES (?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE "
                "SET id=excluded.id, source_kind=excluded.source_kind, "
                "digest_json=excluded.digest_json, created_at=excluded.created_at",
                (
                    digest.id,
                    digest.source_id,
                    digest.source_kind,
                    digest.model_dump_json(),
                    digest.created_at.isoformat(),
                ),
            )
        )

    async def get_digest(self, source_id: str) -> SourceDigest | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT digest_json FROM source_digests WHERE source_id=?", (source_id,)
            ).fetchone()
        )
        return SourceDigest.model_validate_json(row["digest_json"]) if row else None

    async def list_recent_digests(self, limit: int = 5) -> list[SourceDigest]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT digest_json FROM source_digests ORDER BY created_at DESC, rowid DESC "
                "LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return [SourceDigest.model_validate_json(r["digest_json"]) for r in rows]
