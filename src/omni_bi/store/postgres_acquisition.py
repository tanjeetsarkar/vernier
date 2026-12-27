"""PostgreSQL persistence for blocked acquisition attempts and manual clips."""

from __future__ import annotations

import asyncpg

from omni_bi.acquisition_models import BlockedSource
from omni_bi.models import Document
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.postgres_base import pg_require_project
from omni_bi.store.postgres_investigation import pg_link_blocked_node
from omni_bi.store.postgres_knowledge import PostgresKnowledgeMixin


class PostgresAcquisitionMixin(PostgresKnowledgeMixin):
    async def save_blocked_source(self, source: BlockedSource) -> BlockedSource:
        async with self._tx() as conn:
            await pg_require_project(conn, source.project_id, active=True)
            payload = await conn.fetchval(
                "SELECT payload FROM blocked_sources WHERE project_id=$1 AND original_url=$2",
                source.project_id,
                source.original_url,
            )
            if payload is not None:
                previous = BlockedSource.model_validate_json(payload)
                if previous.resolved_document_id is not None:
                    return previous
                source.id = previous.id
            await conn.execute(
                """INSERT INTO blocked_sources(id, project_id, original_url, attempted_at, payload)
                   VALUES ($1,$2,$3,$4,$5)
                   ON CONFLICT(project_id, original_url) DO UPDATE SET
                   attempted_at=EXCLUDED.attempted_at, payload=EXCLUDED.payload""",
                source.id,
                source.project_id,
                source.original_url,
                source.attempted_at.isoformat(),
                source.model_dump_json(),
            )
            await pg_link_blocked_node(conn, source)
            return source

    async def list_blocked_sources(self, project_id: str) -> list[BlockedSource]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT payload FROM blocked_sources WHERE project_id=$1 ORDER BY attempted_at DESC",
                project_id,
            )
        return [BlockedSource.model_validate_json(r["payload"]) for r in rows]

    async def get_blocked_source(self, project_id: str, source_id: str) -> BlockedSource | None:
        async with self._acquire() as conn:
            return await self._blocked(conn, project_id, source_id)

    @staticmethod
    async def _blocked(
        conn: asyncpg.Connection, project_id: str, source_id: str
    ) -> BlockedSource | None:
        payload = await conn.fetchval(
            "SELECT payload FROM blocked_sources WHERE project_id=$1 AND id=$2",
            project_id,
            source_id,
        )
        return BlockedSource.model_validate_json(payload) if payload is not None else None

    async def save_manual_clip(
        self, project_id: str, source_id: str, document: Document, clip_sha256: str
    ) -> BlockedSource:
        async with self._tx() as conn:
            await pg_require_project(conn, project_id, active=True)
            source = await self._blocked(conn, project_id, source_id)
            if source is None:
                raise SourceNotFoundError("blocked source not found")
            if source.resolved_document_id is not None and source.clip_sha256 != clip_sha256:
                raise ProjectConflictError("blocked source already has a manual clip")
            if document.metadata.get("blocked_snapshot_sha256") != source.snapshot_sha256:
                raise ProjectConflictError("blocked source changed; retry the manual clip")
            stored_id, _ = await self._write_document(conn, document, None, project_id)
            source.ui_state = "normal"
            source.resolved_document_id = stored_id
            source.clip_sha256 = clip_sha256
            await conn.execute(
                "UPDATE blocked_sources SET payload=$1 WHERE id=$2",
                source.model_dump_json(),
                source.id,
            )
            await pg_link_blocked_node(conn, source)
            return source
