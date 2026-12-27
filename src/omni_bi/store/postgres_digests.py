"""PostgreSQL auto-digest persistence."""

from __future__ import annotations

import asyncpg

from omni_bi.digest import document_digest, with_document_comparison
from omni_bi.models import SourceDigest
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.postgres_base import PostgresBase, iso_utc
from omni_bi.store.postgres_knowledge import pg_row_to_dataset, pg_row_to_document


class PostgresDigestMixin(PostgresBase):
    async def upsert_digest(self, digest: SourceDigest) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO source_digests (id, source_id, source_kind, digest_json, created_at,"
                " context_free) VALUES ($1,$2,$3,$4,$5,1) ON CONFLICT(source_id) DO UPDATE "
                "SET id=EXCLUDED.id, source_kind=EXCLUDED.source_kind, "
                "digest_json=EXCLUDED.digest_json, created_at=EXCLUDED.created_at, context_free=1",
                digest.id,
                digest.source_id,
                digest.source_kind,
                digest.model_dump_json(),
                iso_utc(digest.created_at),
            )

    async def get_digest(
        self, source_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SourceDigest | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT d.digest_json, d.context_free FROM source_digests d"
                " JOIN project_sources p USING(source_id) WHERE d.source_id=$1 AND p.project_id=$2",
                source_id,
                project_id,
            )
            if row is None:
                return None
            return (await self._read_digests(conn, [row], project_id))[0]

    async def list_recent_digests(
        self, limit: int = 5, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[SourceDigest]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT d.digest_json, d.context_free FROM source_digests d"
                " JOIN project_sources p USING(source_id)"
                " WHERE p.project_id=$1 ORDER BY d.created_at DESC, d.id DESC LIMIT $2",
                project_id,
                limit,
            )
            return await self._read_digests(conn, rows, project_id)

    async def _read_digests(
        self, conn: asyncpg.Connection, rows: list[asyncpg.Record], project_id: str
    ) -> list[SourceDigest]:
        latest = await conn.fetchrow(
            "SELECT d.* FROM datasets d JOIN project_sources p ON d.id=p.source_id "
            "WHERE p.project_id=$1 ORDER BY d.ingested_at DESC LIMIT 1",
            project_id,
        )
        dataset = pg_row_to_dataset(latest) if latest else None
        digests: list[SourceDigest] = []
        for row in rows:
            digest = SourceDigest.model_validate_json(row["digest_json"])
            if digest.source_kind == "document" and not row["context_free"]:
                doc = await conn.fetchrow("SELECT * FROM documents WHERE id=$1", digest.source_id)
                if doc is not None:
                    digest = document_digest(pg_row_to_document(doc)).model_copy(
                        update={"id": digest.id, "created_at": digest.created_at}
                    )
            digests.append(with_document_comparison(digest, dataset))
        return digests
