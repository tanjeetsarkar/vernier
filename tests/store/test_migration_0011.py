"""Alembic 0010 -> 0011 upgrade/downgrade roundtrip tests for SQLite and PostgreSQL 17."""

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
EXPECTED_V2_1_TABLES = {
    "report_blueprints",
    "report_version_diffs",
    "runtime_settings",
    "llm_providers",
}
EXPECTED_USER_COLS = {
    "monthly_token_limit",
    "monthly_usd_limit",
    "default_model_id",
    "preferences_json",
}


def _alembic_cfg() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def test_sqlite_migration_0011_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "mig_0011.db"
    monkeypatch.setenv("OMNI_DATABASE_URL", f"sqlite:///{db_path}")
    cfg = _alembic_cfg()

    command.upgrade(cfg, "0011_v2_1_blueprints_settings_and_users")
    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= EXPECTED_V2_1_TABLES
    user_cols = {r[1] for r in con.execute("PRAGMA table_info(local_users)")}
    assert user_cols >= EXPECTED_USER_COLS
    ver = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert ver == "13"
    assert SCHEMA_VERSION == 14
    con.close()

    command.downgrade(cfg, "0010_v2_0_harness_skills_and_checkpoints")
    con = sqlite3.connect(db_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not (EXPECTED_V2_1_TABLES & tables)
    user_cols = {r[1] for r in con.execute("PRAGMA table_info(local_users)")}
    assert not (EXPECTED_USER_COLS & user_cols)
    ver = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert ver == "12"
    con.close()

    command.upgrade(cfg, "0011_v2_1_blueprints_settings_and_users")
    store = SQLiteStore(db_path, embedding_dim=64)
    assert store.embedding_dim == 64


async def test_postgres_migration_0011_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    from omni_bi.store.postgres_base import normalize_asyncpg_dsn

    admin_dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = admin_dsn.rsplit("/", 1)
    test_db = "vernier_test_mig_0011"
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
        await asyncio.to_thread(command.upgrade, cfg, "0011_v2_1_blueprints_settings_and_users")
        conn = await asyncpg.connect(target_dsn)
        try:
            tables = {
                r["tablename"]
                for r in await conn.fetch(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                )
            }
            assert tables >= EXPECTED_V2_1_TABLES
            user_cols = {
                r["column_name"]
                for r in await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name='local_users'"
                )
            }
            assert user_cols >= EXPECTED_USER_COLS
            ver = await conn.fetchval("SELECT value FROM meta WHERE key='schema_version'")
            assert ver == "13"
        finally:
            await conn.close()

        await asyncio.to_thread(command.downgrade, cfg, "0010_v2_0_harness_skills_and_checkpoints")
        conn = await asyncpg.connect(target_dsn)
        try:
            tables = {
                r["tablename"]
                for r in await conn.fetch(
                    "SELECT tablename FROM pg_tables WHERE schemaname='public'"
                )
            }
            assert not (EXPECTED_V2_1_TABLES & tables)
        finally:
            await conn.close()

        await asyncio.to_thread(command.upgrade, cfg, "0011_v2_1_blueprints_settings_and_users")
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
