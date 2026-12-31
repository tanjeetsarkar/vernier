"""Alembic 0011 -> 0012 upgrade/downgrade tests dropping dead v0.1 `entities`/`edges`."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from omni_bi.store.sqlite_base import SCHEMA_VERSION
from omni_bi.store.sqlite_store import SQLiteStore

ROOT = Path(__file__).resolve().parents[2]
DROPPED = {"entities", "edges"}


def _alembic_cfg() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def test_sqlite_migration_0012_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "mig_0012.db"
    monkeypatch.setenv("OMNI_DATABASE_URL", f"sqlite:///{db_path}")
    cfg = _alembic_cfg()

    command.upgrade(cfg, "0011_v2_1_blueprints_settings_and_users")
    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= DROPPED
    con.close()

    command.upgrade(cfg, "head")
    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not (DROPPED & tables)
    ver = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert ver == str(SCHEMA_VERSION) == "14"
    con.close()

    command.downgrade(cfg, "0011_v2_1_blueprints_settings_and_users")
    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= DROPPED
    ver = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert ver == "13"
    con.close()

    command.upgrade(cfg, "head")
    store = SQLiteStore(db_path, embedding_dim=64)
    assert store.embedding_dim == 64


async def test_postgres_migration_0012_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn

    admin_dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = admin_dsn.rsplit("/", 1)
    test_db = "vernier_test_mig_0012"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    try:
        target_dsn = f"{base_dsn}/{test_db}"
        monkeypatch.setenv("OMNI_DATABASE_URL", target_dsn)
        cfg = _alembic_cfg()
        await asyncio.to_thread(command.upgrade, cfg, "head")
        conn = await asyncpg.connect(target_dsn)
        try:
            tables = {
                r["tablename"]
                for r in await conn.fetch(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                )
            }
            assert not (DROPPED & tables)
            ver = await conn.fetchval("SELECT value FROM meta WHERE key='schema_version'")
            assert ver == "14"
        finally:
            await conn.close()

        await asyncio.to_thread(command.downgrade, cfg, "0011_v2_1_blueprints_settings_and_users")
        conn = await asyncpg.connect(target_dsn)
        try:
            tables = {
                r["tablename"]
                for r in await conn.fetch(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                )
            }
            assert tables >= DROPPED
        finally:
            await conn.close()

        await asyncio.to_thread(command.upgrade, cfg, "head")
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
