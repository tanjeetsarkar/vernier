"""Persist blocked attempts and manual evidence references per project."""

from __future__ import annotations

import sqlite3

from omni_bi.acquisition_models import BlockedSource
from omni_bi.models import Document
from omni_bi.store.base import ProjectConflictError, SourceNotFoundError
from omni_bi.store.sqlite_investigation_schema import link_blocked_node
from omni_bi.store.sqlite_knowledge import KnowledgeMixin
from omni_bi.store.sqlite_project_schema import require_project


class AcquisitionMixin(KnowledgeMixin):
    async def save_blocked_source(self, source: BlockedSource) -> BlockedSource:
        def save(conn: sqlite3.Connection) -> BlockedSource:
            require_project(conn, source.project_id, active=True)
            row = conn.execute(
                "SELECT payload FROM blocked_sources WHERE project_id=? AND original_url=?",
                (source.project_id, source.original_url),
            ).fetchone()
            if row is not None:
                previous = BlockedSource.model_validate_json(row["payload"])
                if previous.resolved_document_id is not None:
                    return previous
                source.id = previous.id
            conn.execute(
                """INSERT INTO blocked_sources(id,project_id,original_url,attempted_at,payload)
                   VALUES (?,?,?,?,?) ON CONFLICT(project_id,original_url) DO UPDATE SET
                   attempted_at=excluded.attempted_at, payload=excluded.payload""",
                (
                    source.id,
                    source.project_id,
                    source.original_url,
                    source.attempted_at.isoformat(),
                    source.model_dump_json(),
                ),
            )
            link_blocked_node(conn, source)
            return source

        return await self._call_tx(save)

    async def list_blocked_sources(self, project_id: str) -> list[BlockedSource]:
        def load() -> list[BlockedSource]:
            rows = self._conn.execute(
                "SELECT payload FROM blocked_sources WHERE project_id=? ORDER BY attempted_at DESC",
                (project_id,),
            )
            return [BlockedSource.model_validate_json(row["payload"]) for row in rows]

        return await self._call(load)

    async def get_blocked_source(self, project_id: str, source_id: str) -> BlockedSource | None:
        return await self._call(self._blocked, self._conn, project_id, source_id)

    @staticmethod
    def _blocked(conn: sqlite3.Connection, project_id: str, source_id: str) -> BlockedSource | None:
        row = conn.execute(
            "SELECT payload FROM blocked_sources WHERE project_id=? AND id=?",
            (project_id, source_id),
        ).fetchone()
        return BlockedSource.model_validate_json(row["payload"]) if row else None

    async def save_manual_clip(
        self, project_id: str, source_id: str, document: Document, clip_sha256: str
    ) -> BlockedSource:
        def resolve(conn: sqlite3.Connection) -> BlockedSource:
            require_project(conn, project_id, active=True)
            source = self._blocked(conn, project_id, source_id)
            if source is None:
                raise SourceNotFoundError("blocked source not found")
            if source.resolved_document_id is not None and source.clip_sha256 != clip_sha256:
                raise ProjectConflictError("blocked source already has a manual clip")
            if document.metadata.get("blocked_snapshot_sha256") != source.snapshot_sha256:
                raise ProjectConflictError("blocked source changed; retry the manual clip")
            stored_id, _ = self._write_document(conn, document, None, project_id)
            source.ui_state = "normal"
            source.resolved_document_id = stored_id
            source.clip_sha256 = clip_sha256
            conn.execute(
                "UPDATE blocked_sources SET payload=? WHERE id=?",
                (source.model_dump_json(), source.id),
            )
            link_blocked_node(conn, source)
            return source

        return await self._call_tx(resolve)
