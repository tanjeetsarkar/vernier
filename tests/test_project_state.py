"""Tests for v1.2 M11.1 project session state persistence, API, and Alembic 0008 migration."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from alembic.config import Config

from alembic import command
from omni_bi.api.app import create_app
from omni_bi.ontology.schema import OntologyNode
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from omni_bi.services import Services
from omni_bi.store.sqlite_base import SCHEMA_VERSION
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import TEST_DIM

ROOT = Path(__file__).resolve().parents[1]


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.resolve()}")
    return cfg


@pytest.fixture
async def client(services: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


def _make_report(project_id: str, report_id: str, title: str) -> LivingReport:
    return LivingReport(
        report_id=report_id,
        project_id=project_id,
        title=title,
        subject=title,
        version=1,
        blocks=[
            ReportBlock(
                block_id="exec_summary",
                kind=BlockKind.EXECUTIVE_SUMMARY,
                title="Executive Summary",
                order=0,
                payload={"markdown": f"Summary for {title}"},
                updated_in_version=1,
            )
        ],
        updated_at=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
    )


async def test_project_state_round_trip_across_two_projects(
    client: httpx.AsyncClient, services: Services
) -> None:
    assert (await client.get("/v1/projects/prj_missing/state")).status_code == 404

    empty = await client.get("/v1/projects/prj_default/state")
    assert empty.status_code == 200
    assert empty.json() == {
        "project_id": "prj_default",
        "active_thread_id": None,
        "stage_mode": "report",
        "report": None,
        "messages": [],
        "ontology_node_count": 0,
    }

    proj_a = (await client.post("/v1/projects", json={"name": "Project A"})).json()["id"]
    proj_b = (await client.post("/v1/projects", json={"name": "Project B"})).json()["id"]

    thread_a1 = (
        await client.post("/v1/threads", json={"title": "A Thread 1", "project_id": proj_a})
    ).json()["id"]
    thread_b1 = (
        await client.post("/v1/threads", json={"title": "B Thread 1", "project_id": proj_b})
    ).json()["id"]

    # Creating a thread auto-updates last_active_thread_id.
    state_a = (await client.get(f"/v1/projects/{proj_a}/state")).json()
    assert state_a["active_thread_id"] == thread_a1
    state_b = (await client.get(f"/v1/projects/{proj_b}/state")).json()
    assert state_b["active_thread_id"] == thread_b1

    # Start a run on a second thread in Project A; verify last_active_thread_id updates.
    thread_a2 = (
        await client.post("/v1/threads", json={"title": "A Thread 2", "project_id": proj_a})
    ).json()["id"]
    run_resp = await client.post(
        f"/v1/threads/{thread_a2}/runs",
        params={"project_id": proj_a},
        json={"prompt": "Analyze Project A metrics"},
    )
    assert run_resp.status_code == 202
    run_id = run_resp.json()["id"]

    # Save report & ontology node for Project A, and a separate report for Project B.
    await services.store.save_living_report(_make_report(proj_a, "rpt_a", "Report A"), run_id=run_id)
    await services.store.save_living_report(_make_report(proj_b, "rpt_b", "Report B"))
    await services.store.upsert_ontology_graph(
        proj_a,
        [
            OntologyNode(
                node_id="node_a1",
                project_id=proj_a,
                label="Supabase",
                entity_type="Entity",
                updated_at=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
            )
        ],
        [],
    )

    # Patch stage mode independently on both projects without disturbing active_thread_id.
    patched_a = await client.patch(f"/v1/projects/{proj_a}/state", json={"stage_mode": "ontology"})
    assert patched_a.status_code == 200
    assert patched_a.json()["stage_mode"] == "ontology"
    assert patched_a.json()["active_thread_id"] == thread_a2
    assert patched_a.json()["report"]["report_id"] == "rpt_a"
    assert patched_a.json()["ontology_node_count"] == 1
    assert [m["run_id"] for m in patched_a.json()["messages"]] == [run_id]

    patched_b = await client.patch(f"/v1/projects/{proj_b}/state", json={"stage_mode": "data"})
    assert patched_b.status_code == 200
    assert patched_b.json()["stage_mode"] == "data"
    assert patched_b.json()["active_thread_id"] == thread_b1
    assert patched_b.json()["report"]["report_id"] == "rpt_b"
    assert patched_b.json()["ontology_node_count"] == 0
    assert patched_b.json()["messages"] == []

    # Switching back to thread_a1 updates active thread; cross-project thread is rejected.
    assert (
        await client.patch(f"/v1/projects/{proj_a}/state", json={"active_thread_id": thread_b1})
    ).status_code == 404
    assert (
        await client.patch(f"/v1/projects/{proj_a}/state", json={"stage_mode": "invalid"})
    ).status_code == 422

    switched_a = await client.patch(
        f"/v1/projects/{proj_a}/state", json={"active_thread_id": thread_a1}
    )
    assert switched_a.status_code == 200
    assert switched_a.json()["active_thread_id"] == thread_a1
    assert switched_a.json()["stage_mode"] == "ontology"
    assert switched_a.json()["messages"] == []

    # Explicit null clears active_thread_id and stays null on subsequent GET.
    cleared = await client.patch(f"/v1/projects/{proj_a}/state", json={"active_thread_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["active_thread_id"] is None
    assert (await client.get(f"/v1/projects/{proj_a}/state")).json()["active_thread_id"] is None

    # Project B remains completely untouched.
    final_b = (await client.get(f"/v1/projects/{proj_b}/state")).json()
    assert final_b["active_thread_id"] == thread_b1
    assert final_b["stage_mode"] == "data"
    assert final_b["report"]["report_id"] == "rpt_b"


async def test_alembic_0008_upgrade_backfill_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "v1_1.db"
    cfg = _alembic_config(db_path)

    # Upgrade to 0007 (pre-M11), insert a project and thread, then upgrade to head (0008).
    command.upgrade(cfg, "0007_v1_1_intelligence_layer")
    with sqlite3.connect(db_path) as conn:
        now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC).isoformat()
        conn.execute(
            "INSERT INTO threads (id, title, created_at, updated_at, project_id) "
            "VALUES ('thr_pre', 'Existing thread', ?, ?, 'prj_default')",
            (now, now),
        )
        conn.commit()

    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        tables = {
            str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"audit_events", "usage_telemetry"} <= tables
        proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects)")}
        assert {"last_active_thread_id", "last_stage_mode"} <= proj_cols
        row = conn.execute(
            "SELECT last_active_thread_id, last_stage_mode FROM projects WHERE id='prj_default'"
        ).fetchone()
        assert row == ("thr_pre", "report")
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver == (str(SCHEMA_VERSION),)

    # SQLiteStore opens migrated DB cleanly.
    store = SQLiteStore(db_path, embedding_dim=TEST_DIM)
    assert await store.get_project_state("prj_default") == ("thr_pre", "report")
    await store.close()

    # Downgrade cleanly back to 0007 and re-upgrade.
    command.downgrade(cfg, "0007_v1_1_intelligence_layer")
    with sqlite3.connect(db_path) as conn:
        tables = {
            str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "audit_events" not in tables and "usage_telemetry" not in tables
        proj_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(projects)")}
        assert "last_active_thread_id" not in proj_cols and "last_stage_mode" not in proj_cols
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver == ("9",)

    command.upgrade(cfg, "head")
