"""PostgreSQL 17 (`asyncpg` + `pgvector`) connection pool, schema bootstrap, and helpers."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Self, cast

import asyncpg
from pgvector.asyncpg import register_vector

from omni_bi.project_models import ProjectSourceKind
from omni_bi.store.base import (
    EmbeddingDimMismatchError,
    ProjectConflictError,
    ProjectNotFoundError,
)

_PROJECT_MEMORY_GIN_EXPR = (
    "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(rule_text, '') "
    "|| ' ' || coalesce(trigger_keywords_json, ''))"
)

_STOPWORDS = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does",
        "for", "from", "how", "in", "is", "it", "of", "on", "or", "the", "to",
        "was", "were", "what", "when", "where", "which", "who", "why", "will",
        "with", "should", "whether", "we", "our",
    ]
)


def normalize_asyncpg_dsn(dsn: str) -> str:
    """Convert SQLAlchemy-style `postgresql+asyncpg://` DSNs into plain `asyncpg` DSNs."""
    if dsn.startswith("postgresql+asyncpg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+asyncpg://")
    if dsn.startswith("postgres://"):
        return "postgresql://" + dsn.removeprefix("postgres://")
    return dsn


def pg_tsquery_or(text: str) -> str | None:
    """Build a safe `to_tsquery('english', ...)` OR expression of alphanumeric terms."""
    terms = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1 and t not in _STOPWORDS]
    unique = list(dict.fromkeys(terms))
    return " | ".join(unique) if unique else None


def iso_utc(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt is not None else None


def parse_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)


def parse_dt_req(value: str | datetime) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


async def pg_require_project(
    conn: asyncpg.Connection, project_id: str, *, active: bool = False
) -> asyncpg.Record:
    row = await conn.fetchrow("SELECT * FROM projects WHERE id=$1", project_id)
    if row is None:
        raise ProjectNotFoundError("project not found")
    if active and row["status"] != "active":
        raise ProjectConflictError("project is archived")
    return row


async def pg_link_source(
    conn: asyncpg.Connection, project_id: str, source_id: str, kind: ProjectSourceKind
) -> None:
    now = datetime.now(UTC).isoformat()
    status = await conn.execute(
        "INSERT INTO project_sources (project_id, source_id, source_kind, linked_at) "
        "VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
        project_id,
        source_id,
        kind,
        now,
    )
    if status.endswith(" 1"):
        await conn.execute(
            "UPDATE projects SET updated_at=$1 WHERE id=$2", now, project_id
        )


def row_count(status: str) -> int:
    """Extract affected row count from an `asyncpg` command tag like `'UPDATE 1'`."""
    parts = status.rsplit(" ", 1)
    return int(parts[-1]) if parts and parts[-1].isdigit() else 0


class PostgresBase:
    """Owns an `asyncpg.Pool` registered with `pgvector` and dynamic vector/FTS indexes."""

    def __init__(self, pool: asyncpg.Pool, *, embedding_dim: int = 768) -> None:
        self._pool = pool
        self.embedding_dim = int(embedding_dim)

    @property
    def pool(self) -> asyncpg.Pool:
        """Expose the underlying `asyncpg.Pool` so sibling Postgres adapters can share it."""
        return self._pool

    @classmethod
    async def create(
        cls,
        dsn: str,
        *,
        embedding_dim: int = 768,
        min_size: int = 2,
        max_size: int = 10,
    ) -> Self:
        clean_dsn = normalize_asyncpg_dsn(dsn)
        bootstrap = await asyncpg.connect(clean_dsn)
        try:
            await bootstrap.execute("CREATE EXTENSION IF NOT EXISTS vector")
        finally:
            await bootstrap.close()

        async def _init_conn(conn: asyncpg.Connection) -> None:
            await register_vector(conn)

        pool = await asyncpg.create_pool(
            clean_dsn,
            min_size=max(1, min_size),
            max_size=max(min_size, max_size),
            init=_init_conn,
        )
        store = cls(pool, embedding_dim=embedding_dim)
        try:
            await store._init_schema()
        except BaseException:
            await pool.close()
            raise
        return store

    async def _init_schema(self) -> None:
        dim = self.embedding_dim
        async with self._pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("SELECT value FROM meta WHERE key='embedding_dim'")
            if row is None:
                await conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('embedding_dim', $1) "
                    "ON CONFLICT (key) DO NOTHING",
                    str(dim),
                )
            elif int(row["value"]) != dim:
                raise EmbeddingDimMismatchError(
                    f"database uses EMBEDDING_DIM={row['value']} but {dim} is configured"
                )
            await conn.execute(
                f"""CREATE TABLE IF NOT EXISTS document_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    chunk_text TEXT NOT NULL,
                    embedding vector({dim}) NOT NULL
                )"""
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_document_chunks_doc_id "
                "ON document_chunks(doc_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_fts_gin "
                "ON documents USING GIN "
                "(to_tsvector('english', coalesce(title, '') || ' ' || coalesce(content_md, '')))"
            )
            existing_pm_idx = await conn.fetchval(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = current_schema() AND indexname = 'idx_project_memory_fts_gin'"
            )
            if existing_pm_idx is not None and "trigger_keywords_json" not in str(existing_pm_idx):
                await conn.execute("DROP INDEX IF EXISTS idx_project_memory_fts_gin")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_project_memory_fts_gin "
                f"ON project_memory USING GIN ({_PROJECT_MEMORY_GIN_EXPR})"
            )

    @asynccontextmanager
    async def _acquire(self) -> AsyncIterator[asyncpg.Connection]:
        async with self._pool.acquire() as conn:
            yield cast(asyncpg.Connection, conn)

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[asyncpg.Connection]:
        async with self._pool.acquire() as conn, conn.transaction():
            yield cast(asyncpg.Connection, conn)

    async def ping(self) -> bool:
        async with self._acquire() as conn:
            val = await conn.fetchval("SELECT 1")
            return val == 1

    async def set_worker_heartbeat(self, timestamp: datetime) -> None:
        value = timestamp.astimezone(UTC).isoformat()
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO meta(key, value) VALUES ('worker_heartbeat', $1) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                value,
            )

    async def get_worker_heartbeat(self) -> datetime | None:
        async with self._acquire() as conn:
            value = await conn.fetchval(
                "SELECT value FROM meta WHERE key='worker_heartbeat'"
            )
        return datetime.fromisoformat(str(value)) if value is not None else None

    async def close(self) -> None:
        await self._pool.close()


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=str)
