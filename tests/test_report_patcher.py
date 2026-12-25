"""Unit tests for v1.1 LivingReport patcher, exporters, LLM patch parser, and SQLite store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omni_bi.reports import (
    BlockKind,
    LivingReport,
    ReportBlock,
    ReportPatch,
    apply_report_patches,
    export_report_html,
    export_report_markdown,
    parse_llm_report_patches,
)
from omni_bi.services import Services


def _sample_report() -> LivingReport:
    ts = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    return LivingReport(
        report_id="rpt_test_1",
        project_id="prj_default",
        title="Supabase <Overview> & Risks",
        subject="Supabase",
        pack_id="software_tech",
        version=1,
        covered_facets=["Overview", "Competitors"],
        blocks=[
            ReportBlock(
                block_id="exec_summary",
                kind=BlockKind.EXECUTIVE_SUMMARY,
                title="Executive Summary",
                order=0,
                payload={"markdown": "Open-source Postgres platform with <script>alert(1)</script>."},
                source_ids=["doc_1"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="kpi_strip",
                kind=BlockKind.KPI_STRIP,
                title="Key Metrics",
                order=1,
                payload={"items": [{"label": "Pro Tier", "value": "$25/mo", "delta_label": "base"}]},
                source_ids=["doc_1"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="competitor_matrix",
                kind=BlockKind.COMPARISON_MATRIX,
                title="Competitor Matrix",
                order=2,
                payload={
                    "entities": ["Supabase", "Neon"],
                    "groups": [
                        {
                            "group": "Pricing",
                            "rows": [{"label": "Free Tier", "values": ["500MB", "500MB"]}],
                        }
                    ],
                },
                source_ids=["doc_2"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="pros_cons",
                kind=BlockKind.PROS_CONS,
                title="Strengths & Risks",
                order=3,
                payload={
                    "pros": [{"text": "Full Postgres ecosystem"}],
                    "cons": [{"text": "Cold-start latency"}],
                },
                source_ids=["doc_2"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="primary_chart",
                kind=BlockKind.CHART,
                title="Latency Chart",
                order=4,
                payload={
                    "x_label": "Region",
                    "categories": ["us-east", "eu-west"],
                    "series": [{"name": "p95_ms", "values": [12, 18]}],
                },
                source_ids=["ds_1"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="ontology_snap",
                kind=BlockKind.ONTOLOGY_SNAPSHOT,
                title="Key Entities",
                order=5,
                payload={"nodes": [{"label": "Postgres", "entity_type": "Attribute"}]},
                source_ids=["doc_1"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="old_note",
                kind=BlockKind.NARRATIVE_SECTION,
                title="Scratch Note",
                order=6,
                payload={"markdown": "Temporary note to remove."},
                source_ids=[],
                updated_in_version=1,
            ),
        ],
        updated_at=ts,
    )


def test_apply_report_patches_all_ops_and_immutability() -> None:
    original = _sample_report()
    t2 = original.updated_at + timedelta(minutes=5)
    patches = [
        ReportPatch(
            op="update_block",
            block_id="exec_summary",
            payload={"markdown": "Updated summary with verified pricing."},
            source_ids=["doc_3"],
        ),
        ReportPatch(
            op="upsert_matrix_row",
            block_id="competitor_matrix",
            payload={
                "group": "Pricing",
                "row": {"label": "Free Tier", "values": ["500MB", "0.5GB"], "winner_idx": 0},
            },
            source_ids=["doc_3"],
        ),
        ReportPatch(
            op="upsert_matrix_row",
            block_id="competitor_matrix",
            payload={
                "group": "Ecosystem",
                "label": "Auth Built-in",
                "values": [True, False],
            },
        ),
        ReportPatch(
            op="append_block",
            block_id="dev_reviews",
            kind=BlockKind.NARRATIVE_SECTION,
            title="Developer Reviews",
            payload={"markdown": "Developers praise SQL ergonomics."},
            source_ids=["doc_4"],
        ),
        ReportPatch(op="remove_block", block_id="old_note"),
        ReportPatch(op="update_block", block_id="nonexistent", payload={"markdown": "skip"}),
    ]

    result = apply_report_patches(original, patches, now=t2)
    v2 = result.report

    # Original report was never mutated.
    assert original.version == 1
    assert any(b.block_id == "old_note" for b in original.blocks)
    assert original.blocks[0].source_ids == ["doc_1"]

    assert v2.version == 2
    assert v2.updated_at == t2
    assert result.changed_block_ids == [
        "exec_summary",
        "competitor_matrix",
        "dev_reviews",
        "old_note",
    ]
    by_id = {b.block_id: b for b in v2.blocks}
    assert "old_note" not in by_id
    assert by_id["kpi_strip"].updated_in_version == 1
    assert by_id["exec_summary"].updated_in_version == 2
    assert by_id["exec_summary"].source_ids == ["doc_1", "doc_3"]
    assert by_id["dev_reviews"].updated_in_version == 2
    assert [b.order for b in v2.blocks] == list(range(len(v2.blocks)))

    groups = {g["group"]: g["rows"] for g in by_id["competitor_matrix"].payload["groups"]}
    assert groups["Pricing"][0]["values"] == ["500MB", "0.5GB"]
    assert groups["Pricing"][0]["winner_idx"] == 0
    assert groups["Ecosystem"][0]["label"] == "Auth Built-in"


def test_patcher_noop_and_validation_errors() -> None:
    report = _sample_report()

    noop = apply_report_patches(
        report,
        [ReportPatch(op="remove_block", block_id="missing_block")],
    )
    assert noop.report.version == 1
    assert noop.changed_block_ids == []

    with pytest.raises(ValueError, match="expected 2 matching entities"):
        apply_report_patches(
            report,
            [
                ReportPatch(
                    op="upsert_matrix_row",
                    block_id="competitor_matrix",
                    payload={"group": "Pricing", "label": "Bad", "values": ["only_one"]},
                )
            ],
        )

    with pytest.raises(ValueError, match="requires kind"):
        apply_report_patches(
            report,
            [ReportPatch(op="append_block", block_id="new_without_kind")],
        )

    # append_block on an existing block_id updates idempotently.
    idem = apply_report_patches(
        report,
        [
            ReportPatch(
                op="append_block",
                block_id="kpi_strip",
                title="Updated Metrics",
                payload={"items": [{"label": "Users", "value": "100k"}]},
            )
        ],
    )
    assert idem.report.version == 2
    kpi = next(b for b in idem.report.blocks if b.block_id == "kpi_strip")
    assert kpi.title == "Updated Metrics"
    assert kpi.payload["items"][0]["value"] == "100k"


def test_exports_markdown_and_xss_safe_html() -> None:
    report = _sample_report()
    md = export_report_markdown(report)
    assert "# Supabase <Overview> & Risks" in md
    assert "**Version:** v1" in md
    assert "| Attribute | Supabase | Neon |" in md
    assert "### Strengths" in md and "Full Postgres ecosystem" in md
    assert "| us-east | 12 |" in md
    assert "**Postgres** (Attribute)" in md

    rendered_html = export_report_html(report)
    assert "<script>alert(1)</script>" not in rendered_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered_html
    assert "Supabase &lt;Overview&gt; &amp; Risks" in rendered_html
    assert "Updated in v1" in rendered_html


def test_parse_llm_report_patches() -> None:
    report = _sample_report()
    raw = (
        "Here are the updates:\n```json\n"
        '{"patches": ['
        '{"op": "update_block", "block_id": "exec_summary", "payload": {"markdown": "New"}},'
        '{"op": "invalid_op", "block_id": "bad"}'
        "]}\n```"
    )
    parsed = parse_llm_report_patches(raw, report)
    assert len(parsed) == 1
    assert parsed[0].op == "update_block"
    assert parse_llm_report_patches("not json at all", report) == []


async def test_sqlite_reports_persistence_and_project_isolation(services: Services) -> None:
    other = await services.store.create_project("Other Project")
    v1 = _sample_report()
    await services.store.save_living_report(v1, run_id="run_1")

    assert await services.store.get_latest_report(other.id) is None
    loaded = await services.store.get_latest_report("prj_default")
    assert loaded is not None and loaded.version == 1 and len(loaded.blocks) == 7

    patched = apply_report_patches(
        v1,
        [
            ReportPatch(
                op="append_block",
                block_id="pricing_notes",
                kind=BlockKind.NARRATIVE_SECTION,
                title="Pricing Notes",
                payload={"markdown": "Added in v2."},
            )
        ],
    )
    await services.store.save_living_report(
        patched.report,
        changed_block_ids=patched.changed_block_ids,
        patch_summary=[{"op": "append_block", "block_id": "pricing_notes"}],
        run_id="run_2",
    )

    versions = await services.store.list_report_versions(v1.report_id)
    assert [v.version for v in versions] == [1, 2]
    assert versions[1].changed_block_ids == ["pricing_notes"]
    assert versions[1].run_id == "run_2"

    hist_v1 = await services.store.get_report_version(v1.report_id, 1)
    assert hist_v1 is not None and hist_v1.version == 1
    assert all(b.block_id != "pricing_notes" for b in hist_v1.blocks)

    latest = await services.store.get_latest_report("prj_default")
    assert latest is not None and latest.version == 2
    assert any(b.block_id == "pricing_notes" for b in latest.blocks)
