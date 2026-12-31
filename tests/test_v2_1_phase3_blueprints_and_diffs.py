"""v2.1 Phase 3 tests: ReportBlueprint, 0-duplicate merging, locked slots, diffs, and 27 VizTypes."""

from __future__ import annotations

import ast
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import get_args

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.plugins.packs import BUILTIN_PACKS, ResearchPack
from omni_bi.reports import (
    BlockKind,
    LivingReport,
    ReportBlock,
    apply_blueprint_evolution,
    build_default_blueprint,
    compute_report_diff,
    reconcile_turn_into_report,
)
from omni_bi.services import Services
from tests.conftest import TEST_DIM
from tests.integration.conftest import runs_of
from vernier_contracts.reports_v2 import (
    BlueprintEvolutionPatch,
    RichVizSpec,
    SectionSlot,
    VizType,
)
from vernier_harness.report_reconciler import reconcile_for_commit

Install = Callable[[list[MockTurn]], MockLLMClient]


@pytest.fixture
def use_script(seeded: Services) -> Install:
    def install(turns: list[MockTurn]) -> MockLLMClient:
        seeded.llm = MockLLMClient(turns, embedding_dim=TEST_DIM)
        return seeded.llm

    return install


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        c.app = app  # type: ignore[attr-defined]
        yield c


def test_slim_harness_phase3_modules_never_import_omni_bi() -> None:
    for rel in (
        "src/vernier_contracts/reports_v2.py",
        "src/vernier_harness/report_reconciler.py",
    ):
        tree = ast.parse(Path(rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not a.name.startswith("omni_bi") for a in node.names), rel
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("omni_bi"), rel


def test_all_27_viz_types_validate_and_default_blueprints_cover_packs() -> None:
    viz_types = get_args(VizType)
    assert len(viz_types) == 27
    for idx, vt in enumerate(viz_types):
        spec = RichVizSpec(
            viz_id=f"rv_{idx}",
            viz_type=vt,
            title=f"Sample {vt}",
            data=[{"x": "A", "y": 10}],
            backing_sql="SELECT 'A' AS x, 10 AS y",
            snapshot_id="snap_1",
            source_ids=["ds_1"],
        )
        assert spec.viz_type == vt

    for pack in BUILTIN_PACKS:
        bp = build_default_blueprint(pack, report_id="rpt_1", project_id="prj_1")
        assert bp.pack_id == pack.pack_id
        assert 4 <= len(bp.slots) <= bp.max_slots

    custom = ResearchPack(
        pack_id="custom_energy",
        name="Energy",
        description="Grid analytics",
        trigger_keywords=["grid"],
        default_facets=["Capacity", "Outages", "Tariffs"],
        entity_types=["Utility"],
        relation_types=["OPERATES"],
        is_builtin=False,
    )
    cbp = build_default_blueprint(custom, report_id="rpt_2", project_id="prj_1", max_slots=5)
    assert len(cbp.slots) == 5


def test_blueprint_evolution_respects_max_slots_cap() -> None:
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_1", project_id="prj_1", max_slots=6)
    extra = SectionSlot(
        slot_id="extra_orthogonal",
        title="Orthogonal Topic",
        purpose="Brand new topic outside existing slots.",
        order=6,
    )
    updated, log = apply_blueprint_evolution(
        bp, [BlueprintEvolutionPatch(op="add_slot", slot=extra, reason="new dimension")]
    )
    assert len(updated.slots) == 6
    assert log[0]["rejected"] is True


def test_kpi_deltas_computed_in_report_diff() -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    v1 = LivingReport(
        report_id="rpt_k",
        project_id="prj_1",
        title="KPIs",
        subject="Sales",
        version=1,
        blocks=[
            ReportBlock(
                block_id="kpi_strip",
                slot_id="key_metrics",
                kind=BlockKind.KPI_STRIP,
                title="Key Metrics",
                order=0,
                payload={"items": [{"label": "Revenue", "value": "$100", "raw_value": 100}]},
                updated_in_version=1,
            )
        ],
        updated_at=now,
    )
    v2 = v1.model_copy(
        update={
            "version": 2,
            "blocks": [
                v1.blocks[0].model_copy(
                    update={
                        "payload": {"items": [{"label": "Revenue", "value": "$125", "raw_value": 125}]},
                        "updated_in_version": 2,
                    }
                )
            ],
        }
    )
    diff = compute_report_diff(v1, v2, run_id="run_2")
    assert diff.block_diffs[0].kpi_deltas[0]["delta_pct"] == pytest.approx(25.0)


def test_five_sequential_followups_produce_zero_duplicate_sections() -> None:
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_seq", project_id="prj_1")
    report, bp, _d1, _c1 = reconcile_turn_into_report(
        project_id="prj_1",
        existing_report=None,
        existing_blueprint=bp,
        active_pack=BUILTIN_PACKS[0],
        query="Analyze vendor spend across Q1 and Q2",
        answer="Total vendor spend reached $1.2M across 14 vendors.",
    )
    initial_count = len(report.blocks)
    followups = [
        ("How did Q3 vendor payouts spike compared to Q2?", "Q3 payouts jumped 18% due to Apex Civic Works."),
        ("Which contracts were single-bid awards?", "Three awards exceeded $95k with single bids."),
        ("What concentration risk do we face with Apex?", "Single-vendor concentration risk rose to 41%."),
        ("Summarize findings for the executive audit brief.", "Audit found clustering near $100k threshold."),
        ("Any additional notes on approving officers?", "Officer #14 approved 60% of flagged awards."),
    ]
    for q, a in followups:
        report, bp, diff, _changed = reconcile_turn_into_report(
            project_id="prj_1",
            existing_report=report,
            existing_blueprint=bp,
            active_pack=BUILTIN_PACKS[0],
            query=q,
            answer=a,
        )
        assert diff.block_diffs

    assert len(report.blocks) == initial_count
    assert len({b.block_id for b in report.blocks}) == initial_count


async def test_harness_reconciler_emits_rich_viz_and_routes_without_duplicates() -> None:
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_h", project_id="prj_1")
    bundle = await reconcile_for_commit(
        blueprint=bp.model_dump(mode="json"),
        prompt="Show vendor money flow and concentration risk",
        answer="Apex Civic Works poses single-vendor risk.",
        sql_results=[
            {
                "columns": ["source", "target", "amount"],
                "rows": [["City", "Apex", 98000], ["City", "Northstar", 94000]],
                "source_ids": ["ds_1"],
            }
        ],
        observed_ids={"ds_1"},
    )
    assert bundle is not None
    assert any(u.slot_id == "strengths_and_risks" for u in bundle.slot_updates)
    viz = [v for u in bundle.slot_updates for v in u.rich_viz_specs]
    assert viz and viz[0].viz_type == "sankey"


async def test_pre_turn1_draft_blueprint_locked_slot_suggestion_apply_dismiss_and_provenance(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    # Pre-Turn-1: GET /report stays 404 while GET /report/blueprint returns pack default.
    assert (await client.get("/v1/projects/prj_default/report")).status_code == 404
    bp_resp = await client.get("/v1/projects/prj_default/report/blueprint")
    assert bp_resp.status_code == 200
    bp = bp_resp.json()
    assert len(bp["slots"]) >= 5

    # Reject exceeding max_slots.
    too_many = list(bp["slots"])
    for i in range(bp["max_slots"] + 1 - len(too_many)):
        too_many.append(
            {
                "slot_id": f"extra_{i}",
                "title": f"Extra {i}",
                "purpose": "Overflow test",
                "order": len(too_many),
            }
        )
    bad = await client.put(
        "/v1/projects/prj_default/report/blueprint",
        json={"slots": too_many},
    )
    assert bad.status_code == 422

    # Save draft blueprint before Turn 1 with renamed title + locked strengths_and_risks slot.
    slots = [
        {**s, "locked": True} if s["slot_id"] == "strengths_and_risks" else s
        for s in bp["slots"]
    ]
    slots[0] = {**slots[0], "title": "Custom Exec Brief"}
    saved = await client.put(
        "/v1/projects/prj_default/report/blueprint",
        json={"slots": slots},
    )
    assert saved.status_code == 200
    # Draft did NOT create a fake living_reports row.
    assert (await client.get("/v1/projects/prj_default/report")).status_code == 404

    thread_id = (await client.post("/v1/threads", json={"title": "Blueprint test"})).json()["id"]
    use_script(
        [
            MockTurn(
                content="Initial overview of municipal spend.\n\n## Risks\n- Initial risk note."
            )
        ]
    )
    r1_id = (
        await client.post(
            f"/v1/threads/{thread_id}/runs",
            json={"prompt": "Overview of municipal spend"},
        )
    ).json()["id"]
    await runs_of(client).wait(r1_id)

    rep1 = (await client.get("/v1/projects/prj_default/report")).json()
    risk_blk_v1 = next(b for b in rep1["blocks"] if b["block_id"] == "pros_cons")
    assert risk_blk_v1["locked"] is True
    v1_cons = risk_blk_v1["payload"]["cons"]

    # Turn 2 tries to add a risk — MUST NOT overwrite locked strengths_and_risks!
    use_script(
        [
            MockTurn(
                content="New risk: bid rotation risk across two linked vendors."
            )
        ]
    )
    r2_id = (
        await client.post(
            f"/v1/threads/{thread_id}/runs",
            json={"prompt": "Analyze bid rotation risk"},
        )
    ).json()["id"]
    await runs_of(client).wait(r2_id)

    rep2 = (await client.get("/v1/projects/prj_default/report")).json()
    risk_blk_v2 = next(b for b in rep2["blocks"] if b["block_id"] == "pros_cons")
    assert risk_blk_v2["payload"]["cons"] == v1_cons

    diffs = (await client.get("/v1/projects/prj_default/report/diffs")).json()
    suggestion_diff = next(
        d
        for d in diffs
        if any(
            bd["change_type"] == "locked_suggestion"
            and bd["slot_id"] == "strengths_and_risks"
            and bd["status"] == "pending"
            for bd in d["block_diffs"]
        )
    )

    # Apply suggestion explicitly -> now the locked block updates!
    applied = await client.post(
        f"/v1/projects/prj_default/report/diffs/{suggestion_diff['id']}/suggestions/strengths_and_risks/apply"
    )
    assert applied.status_code == 200, applied.text
    rep3 = applied.json()
    risk_blk_v3 = next(b for b in rep3["blocks"] if b["block_id"] == "pros_cons")
    assert any("bid rotation" in str(c.get("text", "")) for c in risk_blk_v3["payload"]["cons"])

    # Block provenance endpoint works.
    prov = await client.get(
        "/v1/projects/prj_default/report/blocks/pros_cons/provenance"
    )
    assert prov.status_code == 200
    assert prov.json()["block_id"] == "pros_cons"


async def test_preferred_viz_types_honored_and_kpi_grid_never_duplicated() -> None:
    from omni_bi.reports.reconciler import _merge_rich_viz
    from vernier_harness.report_reconciler import _synthesize_rich_viz

    # 1. Duplicate kpi_sparkline_grid entries collapse to exactly one.
    kpi1 = RichVizSpec(viz_id="rv_a", viz_type="kpi_sparkline_grid", title="KPI A", data=[{"label": "Rev", "value": "10"}])
    kpi2 = RichVizSpec(viz_id="rv_b", viz_type="kpi_sparkline_grid", title="KPI B", data=[{"label": "Rev", "value": "20"}])
    merged = _merge_rich_viz([kpi1], [kpi2])
    assert [m.viz_type for m in merged] == ["kpi_sparkline_grid"]
    assert merged[0].data[0]["value"] == "20"

    # 2. Harness honors slot preferred_viz_types for compatible shapes.
    wf = _synthesize_rich_viz(
        [{"columns": ["stage", "delta"], "rows": [["Start", 100], ["Port", -25], ["End", 75]], "source_ids": ["ds_1"]}],
        {"ds_1"},
        preferred_viz=["waterfall", "bar"],
    )
    assert wf and wf[0].viz_type == "waterfall"

    lol = _synthesize_rich_viz(
        [{"columns": ["vendor", "spend"], "rows": [["Apex", 95], ["Northstar", 88]], "source_ids": ["ds_1"]}],
        {"ds_1"},
        preferred_viz=["lollipop", "horizontal_bar"],
    )
    assert lol and lol[0].viz_type == "lollipop"

    # 3. Core derives bullet KPI chart + ontology network_graph from pinned preferred_viz_types.
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_pref", project_id="prj_1")
    bp = bp.model_copy(
        update={
            "slots": [
                s.model_copy(update={"preferred_viz_types": ["kpi_sparkline_grid", "bullet"]})
                if s.slot_id == "key_metrics"
                else s.model_copy(update={"preferred_viz_types": ["comparison_matrix", "network_graph"]})
                if s.slot_id == "comparison_and_entities"
                else s
                for s in bp.slots
            ]
        }
    )
    from omni_bi.models import ViewSpec, utcnow

    matrix_view = ViewSpec(
        id="viz_m1",
        run_id="run_1",
        kind="comparison_matrix",
        title="Vendors",
        spec={"entities": ["Apex", "Northstar"], "groups": [{"group": "Cost", "rows": [{"label": "Bid", "values": ["95k", "88k"]}]}]},
        created_at=utcnow(),
    )
    kpi_view = ViewSpec(
        id="viz_k1",
        run_id="run_1",
        kind="kpi_strip",
        title="Key Metrics",
        spec={"items": [{"label": "Total Spend", "value": "$183k", "raw_value": 183000}, {"label": "Avg Bid", "value": "$91.5k", "raw_value": 91500}]},
        created_at=utcnow(),
    )
    rep, _bp2, _d, _c = reconcile_turn_into_report(
        project_id="prj_1",
        existing_report=None,
        existing_blueprint=bp,
        active_pack=BUILTIN_PACKS[0],
        query="Compare vendors",
        answer="Apex and Northstar lead bids.",
        views=[kpi_view, matrix_view],
        ontology_nodes=[
            {"node_id": "n1", "label": "Apex"},
            {"node_id": "n2", "label": "Director A"},
        ],
        ontology_edges=[
            {"source_node_id": "n1", "target_node_id": "n2", "relation": "LED_BY", "source_id": "doc_1"},
        ],
    )
    by_slot = {b.slot_id: b for b in rep.blocks}
    assert any(rv.viz_type == "bullet" for rv in by_slot["key_metrics"].rich_viz_specs)
    assert sum(1 for rv in by_slot["key_metrics"].rich_viz_specs if rv.viz_type == "kpi_sparkline_grid") <= 1
    assert any(rv.viz_type == "network_graph" for rv in by_slot["comparison_and_entities"].rich_viz_specs)


def test_web_research_unit_safe_hydration_and_create_view_coercion() -> None:
    from omni_bi.models import utcnow
    from omni_bi.plugins.tools.create_view import CreateViewInput
    from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
    from omni_bi.reports.reconciler import hydrate_blueprint_visuals

    # 1. Stringified JSON params coerce cleanly into a dict.
    parsed = CreateViewInput.model_validate(
        {"kind": "brief", "title": "Summary", "params": '{"markdown": "hello"}', "source_ids": []}
    )
    assert parsed.params == {"markdown": "hello"}

    # 2. Unit-safe normalization excludes years/ranges/ages and honors ALL pinned KPI types + empty slots.
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_web", project_id="prj_w")
    bp = bp.model_copy(
        update={
            "slots": [
                s.model_copy(update={"preferred_viz_types": ["kpi_sparkline_grid", "bar", "bullet"]})
                if s.slot_id == "key_metrics"
                else s
                for s in bp.slots
            ]
        }
    )
    rep = LivingReport(
        report_id="rpt_web",
        project_id="prj_w",
        title="Web Research",
        subject="Subject",
        pack_id="general",
        version=1,
        blocks=[
            ReportBlock(
                block_id="kpi_strip",
                slot_id="key_metrics",
                kind=BlockKind.KPI_STRIP,
                title="Key Metrics",
                order=0,
                payload={
                    "items": [
                        {"label": "Net Worth", "value": "$3.1B", "raw_value": 3_100_000_000},
                        {"label": "Loopt Exit", "value": "$43.4M", "raw_value": 43_400_000},
                        {"label": "Age", "value": "41", "raw_value": 41},
                        {"label": "CEO Since", "value": "2019", "raw_value": 2019},
                        {"label": "Tenure", "value": "2014\u20132019", "raw_value": 2014},
                    ]
                },
            )
        ],
        updated_at=utcnow(),
    )
    nodes = [
        {"node_id": "n1", "label": "Entity A", "entity_type": "Organization", "source_id": "doc_1"},
        {"node_id": "n2", "label": "Risk B", "entity_type": "Risk", "source_id": "doc_1"},
        {"node_id": "n3", "label": "Metric C", "entity_type": "Metric", "source_id": "doc_1"},
    ]
    edges = [
        {"source_node_id": "n1", "target_node_id": "n2", "relation": "HAS_RISK", "source_id": "doc_1"},
    ]
    hydrated, _bp2, changed = hydrate_blueprint_visuals(
        rep, bp, ontology_nodes=nodes, ontology_edges=edges, prune_unpinned=True
    )
    by_slot = {b.slot_id: b for b in hydrated.blocks}
    assert "visual_analysis" in by_slot
    assert "comparison_and_entities" in by_slot
    kpi_specs = {rv.viz_type: rv for rv in by_slot["key_metrics"].rich_viz_specs}
    assert {"bar", "bullet"} <= set(kpi_specs)
    # Only the two USD items should be plotted (normalized in USD $M: 3100.0 & 43.4).
    assert [r["label"] for r in kpi_specs["bar"].data] == ["Net Worth", "Loopt Exit"]
    assert [r["value"] for r in kpi_specs["bar"].data] == [3100.0, 43.4]
    assert kpi_specs["bullet"].data[0]["target"] == 1571.7
    assert any(rv.viz_type == "network_graph" for rv in by_slot["comparison_and_entities"].rich_viz_specs)
    assert any(rv.viz_type == "bar" for rv in by_slot["visual_analysis"].rich_viz_specs)
    assert {"kpi_strip", "visual_analysis", "comparison_and_entities"} <= set(changed)

    # 3. Unpinning "bar" from key_metrics prunes auto-derived rv_key_metrics_bar cleanly.
    bp_unpinned = bp.model_copy(
        update={
            "slots": [
                s.model_copy(update={"preferred_viz_types": ["kpi_sparkline_grid", "bullet"]})
                if s.slot_id == "key_metrics"
                else s
                for s in bp.slots
            ]
        }
    )
    pruned, _bp3, _c2 = hydrate_blueprint_visuals(
        hydrated, bp_unpinned, ontology_nodes=nodes, ontology_edges=edges, prune_unpinned=True
    )
    pruned_kpi = next(b for b in pruned.blocks if b.slot_id == "key_metrics")
    assert {rv.viz_type for rv in pruned_kpi.rich_viz_specs} == {"bullet"}
