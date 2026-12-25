"""M8: a v0.1 `omni.db` (no provenance columns) upgrades in place with zero data loss."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from omni_bi.models import ExecutionProvenance, ViewSpec, utcnow
from omni_bi.store.sqlite_base import DDL, SCHEMA_VERSION
from omni_bi.store.sqlite_store import SQLiteStore
from tests.conftest import TEST_DIM

V01_DDL = DDL.replace(
    "    status TEXT NOT NULL,\n    messages_json",
    "    status TEXT NOT NULL,\n    budget_json TEXT NOT NULL,\n    messages_json",
).replace(",\n    provenance_json TEXT NOT NULL DEFAULT '{}'", "")


def make_v01_db(path: Path) -> None:
    assert "provenance_json" not in V01_DDL and "budget_json" in V01_DDL
    conn = sqlite3.connect(path)
    conn.executescript(V01_DDL)
    now = utcnow().isoformat()
    conn.executescript(
        f"""
        INSERT INTO meta VALUES ('embedding_dim', '{TEST_DIM}'), ('schema_version', '1');
        INSERT INTO threads VALUES ('thr_1', 'old thread', '{now}', '{now}');
        INSERT INTO runs (id, thread_id, prompt, status, budget_json, final_answer,
                          created_at, updated_at)
        VALUES ('run_1', 'thr_1', 'old question', 'completed', '{{}}', 'old answer',
                '{now}', '{now}');
        INSERT INTO view_specs VALUES ('viz_1', 'run_1', 'table', 'Old view',
                                       '{{"columns": [], "rows": []}}', '["ds_1"]', '{now}');
        """
    )
    conn.commit()
    conn.close()


async def test_v01_database_upgrades_in_place(tmp_path: Path) -> None:
    path = tmp_path / "omni.db"
    make_v01_db(path)

    store = SQLiteStore(path, embedding_dim=TEST_DIM)
    run = await store.get_run("run_1")
    assert run is not None and run.final_answer == "old answer" and run.provenance is None
    run_cols = {r["name"] for r in store._conn.execute("PRAGMA table_info(runs)")}
    assert "budget_json" not in run_cols
    [view] = await store.list_views("run_1")
    assert view.title == "Old view" and view.source_ids == ["ds_1"] and view.provenance is None

    prov = ExecutionProvenance(sql_queries=["SELECT 1"], rows_analyzed=1)
    await store.update_run("run_1", provenance=prov)
    new_view = ViewSpec(
        id="viz_2", run_id="run_1", kind="table", title="New", spec={}, created_at=utcnow()
    )
    await store.add_view(new_view.model_copy(update={"provenance": prov}))
    await store.close()

    reopened = SQLiteStore(path, embedding_dim=TEST_DIM)  # migration is idempotent
    run = await reopened.get_run("run_1")
    assert run is not None and run.provenance == prov
    assert [v.provenance for v in await reopened.list_views("run_1")] == [None, prov]
    version = reopened._conn.execute("SELECT value FROM meta WHERE key='schema_version'")
    assert version.fetchone()[0] == str(SCHEMA_VERSION)
    await reopened.close()
