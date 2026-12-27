"""Phase 3 tests: Hermes-style bounded memory caps, CAS versioning, frozen snapshot, isolation."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from omni_bi.store.postgres_base import normalize_asyncpg_dsn
from vernier_harness.memory import BoundedMemoryManager, MemoryUpdateInput
from vernier_harness.pg_store import HarnessPgStore

ROOT = Path(__file__).resolve().parents[2]


async def test_bounded_memory_caps_cas_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pg_url = os.environ.get("OMNI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("OMNI_TEST_POSTGRES_URL not set")

    import asyncpg

    dsn = normalize_asyncpg_dsn(pg_url)
    base_dsn, _db = dsn.rsplit("/", 1)
    test_db = "vernier_test_harness_mem"
    admin = await asyncpg.connect(f"{base_dsn}/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{test_db}"')
    finally:
        await admin.close()

    try:
        target_dsn = f"{base_dsn}/{test_db}"
        monkeypatch.setenv("OMNI_DATABASE_URL", target_dsn)
        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        await asyncio.to_thread(command.upgrade, cfg, "head")

        pg = await HarnessPgStore.create(target_dsn)
        try:
            mgr = BoundedMemoryManager(pg, project_char_limit=2_500, user_char_limit=1_500)
            snap_initial = await mgr.snapshot("prj_a", "alice")
            assert snap_initial.project_content == "" and snap_initial.user_content == ""

            # Add + replace + remove
            r1 = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="project", op="add", key_or_text="Fiscal year ends Mar"),
            )
            assert r1["ok"] is True and r1["version"] == 1
            # Previously taken frozen snapshot stays unchanged!
            assert snap_initial.project_content == ""

            # Hard cap enforced on user scope (1500 chars)
            u_ok = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="user", op="add", key_or_text="u" * 900),
            )
            assert u_ok["ok"] is True
            u_overflow = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="user", op="add", key_or_text="v" * 700),
            )
            assert u_overflow["ok"] is False
            assert "budget exceeded" in u_overflow["error"]

            # Hard cap enforced on project scope (2500 chars)
            p_overflow = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="project", op="add", key_or_text="p" * 1000),
            )
            assert p_overflow["ok"] is True
            p_overflow2 = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="project", op="add", key_or_text="q" * 1000),
            )
            assert p_overflow2["ok"] is True
            p_overflow3 = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(scope="project", op="add", key_or_text="r" * 600),
            )
            assert p_overflow3["ok"] is False
            assert "2500" in p_overflow3["error"]

            # Compact via replace -> succeeds and increments version
            rep = await mgr.apply_update(
                project_id="prj_a",
                user_id="alice",
                actor_id="alice",
                params=MemoryUpdateInput(
                    scope="project", op="replace", key_or_text="Fiscal year", replacement="FY ends Mar"
                ),
            )
            assert rep["ok"] is True and rep["version"] == 4

            # Strict isolation between projects and users
            snap_other = await mgr.snapshot("prj_b", "bob")
            assert snap_other.project_content == ""
            assert snap_other.user_content == ""

            snap_alice = await mgr.snapshot("prj_a", "alice")
            assert "FY ends Mar" in snap_alice.project_content
            assert "u" * 20 in snap_alice.user_content
            assert "[11/2500 chars]" in snap_alice.render() or "/2500 chars]" in snap_alice.render()
            assert "/1500 chars]" in snap_alice.render()
        finally:
            await pg.close()
    finally:
        admin = await asyncpg.connect(f"{base_dsn}/postgres")
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
        finally:
            await admin.close()
