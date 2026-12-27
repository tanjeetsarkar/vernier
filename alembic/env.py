"""Alembic migration environment for Vernier (SQLite default, PostgreSQL 17 via OMNI_DATABASE_URL).

Note: `document_chunks_vec` (SQLite `sqlite-vec` `vec0`) and `document_chunks` (PostgreSQL
`pgvector`) depend on runtime `EMBEDDING_DIM`, so they remain managed by `SQLiteBase._init_schema()`
and `PostgresBase._init_schema()` respectively.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event, pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from omni_bi.config import get_settings

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None


def _normalize_pg_async_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url.removeprefix("postgresql://")
    return url


def _resolve_url() -> str:
    explicit = os.environ.get("OMNI_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if explicit:
        return _normalize_pg_async_url(explicit)
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return _normalize_pg_async_url(configured)
    sqlite_path = get_settings().sqlite_path.resolve()
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{sqlite_path}"


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _ensure_pg_alembic_version_width(connection: Connection) -> None:
    """Existing revision IDs exceed Alembic's default VARCHAR(32) on PostgreSQL."""
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version ("
            "version_num VARCHAR(128) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
        )
    )
    connection.execute(
        text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")
    )


def _do_run_migrations(connection: Connection) -> None:
    _ensure_pg_alembic_version_width(connection)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations(url: str) -> None:
    engine = create_async_engine(url, poolclass=pool.NullPool)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_offline() -> None:
    url = _resolve_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    provided = config.attributes.get("connection")
    if provided is not None:
        _do_run_migrations(provided)
        return

    url = _resolve_url()
    if url.startswith("postgresql+asyncpg://"):
        asyncio.run(_run_async_migrations(url))
        return

    if url.startswith("sqlite:///"):
        db_file = url.removeprefix("sqlite:///")
        if db_file and db_file != ":memory:":
            Path(db_file).parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(url, poolclass=pool.NullPool)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _configure_sqlite_connection)

    with engine.begin() as connection:
        _do_run_migrations(connection)
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
