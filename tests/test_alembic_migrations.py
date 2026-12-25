"""Tests for Alembic baseline (`0001`), v1.0 pipeline/watches (`0002`), and worker jobs (`0003`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic.config import Config

from alembic import command
from omni_bi.models import utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.store.sqlite_base import SCHEMA_VERSION
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import TEST_DIM

ROOT = Path(__file__).resolve().parents[1]
V1_TABLES = {"sync_schedules", "pipeline_runs", "dlq_records", "watches", "worker_jobs"}


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.resolve()}")
    return cfg


def _schema_map(db_path: Path) -> dict[str, set[str]]:
    with sqlite3.connect(db_path) as conn:
        tables = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        result: dict[str, set[str]] = {}
        for table in tables:
            if table.startswith(("documents_fts_", "project_memory_fts_", "document_chunks_vec")):
                continue
            if table == "alembic_version":
                continue
            cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
            result[table] = cols
        return result


async def test_alembic_fresh_db_and_sqlite_store_parity(tmp_path: Path) -> None:
    alembic_db = tmp_path / "alembic.db"
    sqlite_db = tmp_path / "sqlite.db"

    command.upgrade(_alembic_config(alembic_db), "head")

    store = SQLiteStore(sqlite_db, embedding_dim=TEST_DIM)
    await store.close()

    alembic_schema = _schema_map(alembic_db)
    sqlite_schema = _schema_map(sqlite_db)

    assert set(alembic_schema) >= V1_TABLES
    assert "budget_json" not in alembic_schema["runs"]
    assert "budget_json" not in sqlite_schema["runs"]
    baseline_from_alembic = {k: v for k, v in alembic_schema.items() if k not in V1_TABLES}
    baseline_from_sqlite = {k: v for k, v in sqlite_schema.items() if k not in V1_TABLES}
    assert baseline_from_alembic == baseline_from_sqlite
    for table in ("sync_schedules", "pipeline_runs", "dlq_records"):
        assert table in sqlite_schema
        assert alembic_schema[table] == sqlite_schema[table]

    with sqlite3.connect(alembic_db) as conn:
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver is not None and int(ver[0]) == SCHEMA_VERSION
        default_prj = conn.execute(
            "SELECT id FROM projects WHERE id=?", (DEFAULT_PROJECT_ID,)
        ).fetchone()
        assert default_prj is not None

    # Opening SQLiteStore over an Alembic-migrated DB succeeds and creates vec0 table.
    reopened = SQLiteStore(alembic_db, embedding_dim=TEST_DIM)
    assert await reopened.ping() is True
    await reopened.set_worker_heartbeat(utcnow())
    assert await reopened.get_worker_heartbeat() is not None
    await reopened.close()


async def test_alembic_upgrades_existing_v03_db_without_data_loss(tmp_path: Path) -> None:
    db_path = tmp_path / "existing.db"
    store = SQLiteStore(db_path, embedding_dim=TEST_DIM)
    thread = await store.create_thread("Preserved thread")
    await store.close()

    command.upgrade(_alembic_config(db_path), "head")

    reopened = SQLiteStore(db_path, embedding_dim=TEST_DIM)
    loaded = await reopened.get_thread(thread.id)
    assert loaded is not None and loaded.title == "Preserved thread"
    await reopened.close()
    assert set(_schema_map(db_path)) >= V1_TABLES


def test_alembic_downgrade_and_reupgrade_v1_revisions(tmp_path: Path) -> None:
    db_path = tmp_path / "roundtrip.db"
    cfg = _alembic_config(db_path)
    command.upgrade(cfg, "head")
    assert set(_schema_map(db_path)) >= V1_TABLES

    command.downgrade(cfg, "0001_v0_3_baseline")
    assert not (V1_TABLES & set(_schema_map(db_path)))
    assert "budget_json" in _schema_map(db_path)["runs"]

    command.upgrade(cfg, "head")
    assert set(_schema_map(db_path)) >= V1_TABLES
    assert "budget_json" not in _schema_map(db_path)["runs"]
