"""Tests for v1.1 ResearchPack registry and Alembic migration `0007_v1_1_intelligence_layer`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic.config import Config

from alembic import command
from omni_bi.config import Settings
from omni_bi.models import utcnow
from omni_bi.plugins.packs import (
    BUILTIN_PACKS,
    ResearchPack,
    get_pack_by_id,
    select_pack_for_query,
)
from omni_bi.plugins.registry import PluginRegistry

ROOT = Path(__file__).resolve().parents[1]
V1_1_TABLES = {
    "living_reports",
    "report_versions",
    "ontology_nodes",
    "ontology_edges",
    "thread_memory",
    "research_packs",
}


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.resolve()}")
    return cfg


def test_builtin_packs_structure_and_transforms(settings: Settings) -> None:
    ids = [p.pack_id for p in BUILTIN_PACKS]
    assert ids == ["general", "pharma_medicine", "software_tech", "finance_market"]

    registry = PluginRegistry.discover(settings)
    for pack in BUILTIN_PACKS:
        assert 4 <= len(pack.default_facets) <= 6
        assert "Subject" in pack.entity_types
        assert pack.relation_types
        assert pack.is_builtin is True
        for transform_name in pack.suggested_transforms:
            assert transform_name in registry.transforms, (
                f"pack {pack.pack_id} references unknown transform {transform_name}"
            )


def test_select_pack_for_query_domains_and_general_fallback() -> None:
    assert (
        select_pack_for_query("Metformin 500mg tablet dosage and side effects").pack_id
        == "pharma_medicine"
    )
    assert select_pack_for_query("Metformin 500mg").pack_id == "pharma_medicine"
    assert (
        select_pack_for_query("Compare Supabase database platform and API").pack_id
        == "software_tech"
    )
    assert (
        select_pack_for_query("Stripe company revenue valuation and competitors").pack_id
        == "finance_market"
    )
    assert select_pack_for_query("History of Nordic coffee culture").pack_id == "general"


def test_select_pack_word_boundary_and_disabled_packs() -> None:
    # Substring false positives (`app` inside `apple`, `api` inside `capital`, `mg` inside `img`).
    assert select_pack_for_query("apple orchard capital img harvest").pack_id == "general"

    # Disabled pack is skipped and falls back cleanly.
    toggled = [
        p.model_copy(update={"enabled": False}) if p.pack_id == "pharma_medicine" else p
        for p in BUILTIN_PACKS
    ]
    assert select_pack_for_query("Metformin tablet dosage", toggled).pack_id == "general"


def test_select_pack_custom_multi_word_keyword() -> None:
    custom = ResearchPack(
        pack_id="energy_grid",
        name="Energy & Grid",
        description="Power grid storage and renewable capacity analysis.",
        trigger_keywords=["solar farm", "battery storage"],
        default_facets=[
            "Grid Overview",
            "Capacity Metrics",
            "Competing Technologies",
            "Policy & Sentiment",
        ],
        entity_types=["Subject", "Organization", "Metric"],
        relation_types=["COMPETES_WITH", "MEASURED_BY"],
        is_builtin=False,
    )
    packs = [*BUILTIN_PACKS, custom]
    assert get_pack_by_id("energy_grid", packs) == custom
    assert (
        select_pack_for_query("Economics of utility battery storage", packs).pack_id
        == "energy_grid"
    )


def test_migration_0007_tables_cross_project_ontology_and_downgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "m6.db"
    cfg = _alembic_config(db_path)
    command.upgrade(cfg, "0007_v1_1_intelligence_layer")

    now = utcnow().isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert tables >= V1_1_TABLES
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver is not None and ver[0] == "9"

        # Two distinct projects can hold the same canonical node_id/edge_id for cross-project bridging.
        conn.execute(
            "INSERT INTO projects (id, name, status, created_at, updated_at) "
            "VALUES ('prj_a', 'A', 'active', ?, ?), ('prj_b', 'B', 'active', ?, ?)",
            (now, now, now, now),
        )
        for pid in ("prj_a", "prj_b"):
            conn.execute(
                "INSERT INTO ontology_nodes "
                "(project_id, node_id, canonical_key, label, entity_type, updated_at) "
                "VALUES (?, 'competitor:supabase', 'supabase', 'Supabase', 'Competitor', ?), "
                "(?, 'subject:postgres', 'postgres', 'Postgres', 'Subject', ?)",
                (pid, now, pid, now),
            )
            conn.execute(
                "INSERT INTO ontology_edges "
                "(project_id, edge_id, source_node_id, target_node_id, relation, "
                "evidence_quote, source_id, created_at) "
                "VALUES (?, 'subject:postgres--COMPETES_WITH--competitor:supabase', "
                "'subject:postgres', 'competitor:supabase', 'COMPETES_WITH', 'quote', 'doc_1', ?)",
                (pid, now),
            )
        count = conn.execute(
            "SELECT COUNT(*) FROM ontology_nodes WHERE canonical_key='supabase'"
        ).fetchone()
        assert count is not None and count[0] == 2

    command.downgrade(cfg, "0006_drop_run_budget")
    with sqlite3.connect(db_path) as conn:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert not (V1_1_TABLES & tables)
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert ver is not None and ver[0] == "8"

    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert tables >= V1_1_TABLES
