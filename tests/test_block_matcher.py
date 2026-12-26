"""Unit tests for v1.2 M11.3 report block matcher and smart in-place merging."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omni_bi.reports import (
    SINGLETON_KINDS,
    BlockKind,
    LivingReport,
    ReportBlock,
    ReportPatch,
    apply_report_patches,
    resolve_patch_operation,
)


def _base_report() -> LivingReport:
    ts = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    return LivingReport(
        report_id="rpt_match",
        project_id="prj_default",
        title="Database Benchmark",
        subject="Databases",
        version=1,
        blocks=[
            ReportBlock(
                block_id="exec_summary",
                kind=BlockKind.EXECUTIVE_SUMMARY,
                title="Executive Summary",
                order=0,
                payload={"markdown": "Initial executive summary.", "citations": ["doc_1"]},
                source_ids=["doc_1"],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="kpi_strip",
                kind=BlockKind.KPI_STRIP,
                title="Key Metrics",
                order=1,
                payload={"items": [{"label": "Latency", "value": "12ms"}]},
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
                block_id="latency_chart",
                kind=BlockKind.CHART,
                title="Regional Latency Metrics",
                order=4,
                payload={
                    "chart_type": "bar",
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
                block_id="pricing_notes",
                kind=BlockKind.NARRATIVE_SECTION,
                title="Cloud Pricing Breakdown",
                order=6,
                payload={"markdown": "Base tier pricing analysis.", "citations": ["doc_2"]},
                source_ids=["doc_2"],
                updated_in_version=1,
            ),
        ],
        updated_at=ts,
    )


@pytest.mark.parametrize("kind", sorted(SINGLETON_KINDS, key=str))
def test_singleton_kinds_resolve_to_existing_block(kind: BlockKind) -> None:
    report = _base_report()
    expected_id = next(b.block_id for b in report.blocks if b.kind == kind)
    patch = ReportPatch(
        op="append_block",
        block_id=f"{kind.value}_v2_duplicate",
        kind=kind,
        title="Brand New Title",
        payload={},
    )
    resolved = resolve_patch_operation(report, patch)
    assert resolved.op == "update_block"
    assert resolved.block_id == expected_id


def test_resolve_patch_operation_exact_similarity_and_passthrough() -> None:
    report = _base_report()

    # Exact block_id always becomes update_block.
    exact = resolve_patch_operation(
        report,
        ReportPatch(op="append_block", block_id="pricing_notes", kind=BlockKind.NARRATIVE_SECTION),
    )
    assert exact.op == "update_block" and exact.block_id == "pricing_notes"

    # Similar title on narrative_section (Jaccard >= 0.55) merges.
    # {"cloud", "pricing", "breakdown"} vs {"cloud", "pricing", "analysis"} -> 2/4 = 0.50 (below)
    # {"cloud", "pricing", "breakdown"} vs {"cloud", "pricing", "breakdown", "update"} -> 3/4 = 0.75
    similar_narrative = resolve_patch_operation(
        report,
        ReportPatch(
            op="append_block",
            block_id="pricing_followup",
            kind=BlockKind.NARRATIVE_SECTION,
            title="Cloud Pricing Breakdown Update",
        ),
    )
    assert similar_narrative.op == "update_block"
    assert similar_narrative.block_id == "pricing_notes"

    # Similar title on chart merges.
    similar_chart = resolve_patch_operation(
        report,
        ReportPatch(
            op="append_block",
            block_id="chart_v2",
            kind=BlockKind.CHART,
            title="Regional Latency Metrics Comparison",
        ),
    )
    assert similar_chart.op == "update_block"
    assert similar_chart.block_id == "latency_chart"

    # Distinct topic stays append_block.
    distinct = resolve_patch_operation(
        report,
        ReportPatch(
            op="append_block",
            block_id="security_review",
            kind=BlockKind.NARRATIVE_SECTION,
            title="Security Compliance Posture",
        ),
    )
    assert distinct.op == "append_block"
    assert distinct.block_id == "security_review"

    # Identical title on a DIFFERENT non-singleton kind does not collide.
    diff_kind = resolve_patch_operation(
        report,
        ReportPatch(
            op="append_block",
            block_id="pricing_chart",
            kind=BlockKind.CHART,
            title="Cloud Pricing Breakdown",
        ),
    )
    assert diff_kind.op == "append_block"
    assert diff_kind.block_id == "pricing_chart"

    # Non-append ops pass through untouched.
    for op in ("update_block", "upsert_matrix_row", "remove_block"):
        raw = ReportPatch(op=op, block_id="pricing_notes")
        assert resolve_patch_operation(report, raw) == raw


def test_smart_merge_pros_cons_matrix_narrative_and_chart() -> None:
    original = _base_report()
    patches = [
        # Duplicate pros_cons append_block with mixed case duplicate + new items.
        ReportPatch(
            op="append_block",
            block_id="pros_cons_v2",
            kind=BlockKind.PROS_CONS,
            payload={
                "pros": [
                    {"text": "full postgres ecosystem"},
                    {"text": "Built-in Auth and Storage"},
                ],
                "cons": [
                    {"text": "Cold-start latency"},
                    {"text": "Vendor extension lock-in"},
                ],
            },
            source_ids=["doc_3"],
        ),
        # Second pros_cons append in the SAME batch also merges without duplicating.
        ReportPatch(
            op="append_block",
            block_id="pros_cons_v3",
            kind=BlockKind.PROS_CONS,
            payload={"pros": [{"text": "Active community"}]},
            source_ids=["doc_4"],
        ),
        # Comparison matrix adding PlanetScale column + updating Free Tier + adding Pro Tier & new group.
        ReportPatch(
            op="append_block",
            block_id="matrix_v2",
            kind=BlockKind.COMPARISON_MATRIX,
            payload={
                "entities": ["PlanetScale", "neon"],
                "groups": [
                    {
                        "group": "Pricing",
                        "rows": [
                            {"label": "Free Tier", "values": ["5GB", "1GB"], "winner_idx": 0},
                            {"label": "Pro Tier", "values": ["$39", "$19"], "winner_idx": 1},
                        ],
                    },
                    {
                        "group": "Scale",
                        "rows": [{"label": "Branching", "values": ["Yes", "Yes"]}],
                    },
                ],
            },
            source_ids=["doc_5"],
        ),
        # Narrative update replaces markdown while unioning citations & source_ids.
        ReportPatch(
            op="append_block",
            block_id="pricing_v2",
            kind=BlockKind.NARRATIVE_SECTION,
            title="Cloud Pricing Breakdown Updated",
            payload={"markdown": "Updated tier analysis.", "citations": ["doc_2", "doc_6"]},
            source_ids=["doc_6"],
        ),
        # Chart with overlapping title updates series in place, preserving chart_type/x_label.
        ReportPatch(
            op="append_block",
            block_id="latency_chart_v2",
            kind=BlockKind.CHART,
            title="Regional Latency Metrics Refresh",
            payload={
                "categories": ["us-east", "eu-west", "ap-south"],
                "series": [{"name": "p95_ms", "values": [10, 15, 22]}],
            },
            source_ids=["ds_2"],
        ),
        # Distinct chart still appends cleanly.
        ReportPatch(
            op="append_block",
            block_id="throughput_chart",
            kind=BlockKind.CHART,
            title="Throughput Queries Per Second",
            payload={
                "categories": ["us-east"],
                "series": [{"name": "qps", "values": [4200]}],
            },
            source_ids=["ds_2"],
        ),
    ]

    result = apply_report_patches(original, patches)
    assert original.version == 1
    assert len(original.blocks) == 7

    updated = result.report
    assert updated.version == 2
    assert len(updated.blocks) == 8  # only throughput_chart appended!
    by_id = {b.block_id: b for b in updated.blocks}

    pros = [x["text"] for x in by_id["pros_cons"].payload["pros"]]
    cons = [x["text"] for x in by_id["pros_cons"].payload["cons"]]
    assert pros == ["Full Postgres ecosystem", "Built-in Auth and Storage", "Active community"]
    assert cons == ["Cold-start latency", "Vendor extension lock-in"]
    assert by_id["pros_cons"].source_ids == ["doc_2", "doc_3", "doc_4"]

    matrix = by_id["competitor_matrix"].payload
    assert matrix["entities"] == ["Supabase", "Neon", "PlanetScale"]
    groups = {g["group"]: {r["label"]: r for r in g["rows"]} for g in matrix["groups"]}
    # Existing Supabase value preserved, Neon updated, PlanetScale added, winner_idx remapped to PlanetScale (2).
    assert groups["Pricing"]["Free Tier"]["values"] == ["500MB", "1GB", "5GB"]
    assert groups["Pricing"]["Free Tier"]["winner_idx"] == 2
    # New row pads Supabase with None, winner_idx remapped to Neon (1).
    assert groups["Pricing"]["Pro Tier"]["values"] == [None, "$19", "$39"]
    assert groups["Pricing"]["Pro Tier"]["winner_idx"] == 1
    assert groups["Scale"]["Branching"]["values"] == [None, "Yes", "Yes"]
    assert by_id["competitor_matrix"].source_ids == ["doc_2", "doc_5"]

    narrative = by_id["pricing_notes"]
    assert narrative.payload["markdown"] == "Updated tier analysis."
    assert narrative.payload["citations"] == ["doc_2", "doc_6"]
    assert narrative.source_ids == ["doc_2", "doc_6"]

    chart = by_id["latency_chart"]
    assert chart.payload["chart_type"] == "bar"
    assert chart.payload["x_label"] == "Region"
    assert chart.payload["categories"] == ["us-east", "eu-west", "ap-south"]
    assert chart.source_ids == ["ds_1", "ds_2"]
    assert "throughput_chart" in by_id
