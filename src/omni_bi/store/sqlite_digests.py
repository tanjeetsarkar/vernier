"""Auto-digest persistence: one `SourceDigest` per dataset/document (regenerated on re-ingest)."""

from __future__ import annotations

import sqlite3

from omni_bi.digest import document_digest, with_document_comparison
from omni_bi.models import SourceDigest
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_knowledge import row_to_dataset, row_to_document


class DigestMixin(SQLiteBase):
    async def upsert_digest(self, digest: SourceDigest) -> None:
        await self._call(
            lambda: self._conn.execute(
                "INSERT INTO source_digests (id, source_id, source_kind, digest_json, created_at,"
                " context_free) VALUES (?,?,?,?,?,1) ON CONFLICT(source_id) DO UPDATE "
                "SET id=excluded.id, source_kind=excluded.source_kind, "
                "digest_json=excluded.digest_json, created_at=excluded.created_at, context_free=1",
                (
                    digest.id,
                    digest.source_id,
                    digest.source_kind,
                    digest.model_dump_json(),
                    digest.created_at.isoformat(),
                ),
            )
        )

    async def get_digest(
        self, source_id: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SourceDigest | None:
        def work() -> SourceDigest | None:
            row = self._conn.execute(
                "SELECT d.digest_json, d.context_free FROM source_digests d"
                " JOIN project_sources p USING(source_id) WHERE d.source_id=? AND p.project_id=?",
                (source_id, project_id),
            ).fetchone()
            return self._read_digests([row], project_id)[0] if row else None

        return await self._call(work)

    async def list_recent_digests(
        self, limit: int = 5, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> list[SourceDigest]:
        def work() -> list[SourceDigest]:
            rows = self._conn.execute(
                "SELECT d.digest_json, d.context_free FROM source_digests d"
                " JOIN project_sources p USING(source_id)"
                " WHERE p.project_id=? ORDER BY d.created_at DESC, d.rowid DESC "
                "LIMIT ?",
                (project_id, limit),
            ).fetchall()
            return self._read_digests(rows, project_id)

        return await self._call(work)

    def _read_digests(self, rows: list[sqlite3.Row], project_id: str) -> list[SourceDigest]:
        latest = self._conn.execute(
            "SELECT d.* FROM datasets d JOIN project_sources p ON d.id=p.source_id "
            "WHERE p.project_id=? ORDER BY d.ingested_at DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        dataset = row_to_dataset(latest) if latest else None
        digests: list[SourceDigest] = []
        for row in rows:
            digest = SourceDigest.model_validate_json(row["digest_json"])
            if digest.source_kind == "document" and not row["context_free"]:
                # v0.2 could embed a dataset's context in a shared document digest.
                doc = self._conn.execute(
                    "SELECT * FROM documents WHERE id=?", (digest.source_id,)
                ).fetchone()
                digest = document_digest(row_to_document(doc)).model_copy(
                    update={"id": digest.id, "created_at": digest.created_at}
                )
            digests.append(with_document_comparison(digest, dataset))
        return digests
