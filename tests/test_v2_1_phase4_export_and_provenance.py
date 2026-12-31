"""v2.1 Phase 4 tests: remote provenance, snapshot lineage, locked-suggestion merge,
dynamic BlueprintEvolutionPatch, 27-type SVG/PNG charts, PDF/DOCX/HTML/MD Fact-Check exports,
SSRF/LFI guards, cross-tenant isolation, and upgraded HITL `export_report` action.
"""

from __future__ import annotations

import asyncio
import io
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args
from xml.etree import ElementTree as ET

import httpx
import pytest
from docx import Document as DocxDocument
from pypdf import PdfReader

from omni_bi.api.app import create_app
from omni_bi.harness.provenance import harvest_provenance_from_tool_outputs
from omni_bi.models import (
    ColumnProfile,
    Dataset,
    Decision,
    DecisionOption,
    Document,
    Run,
    ViewSpec,
    new_id,
    utcnow,
)
from omni_bi.plugins.actions.export_report import ExportReportAction, ExportReportInput
from omni_bi.plugins.packs import BUILTIN_PACKS
from omni_bi.reports import (
    BlockKind,
    LivingReport,
    ReportBlock,
    build_default_blueprint,
    compute_report_diff,
    export_report_docx,
    export_report_html,
    export_report_markdown,
    export_report_pdf,
    render_rich_viz_svg,
    svg_to_png_bytes,
    views_to_rich_viz_specs,
)
from omni_bi.reports.exporters import render_html_to_pdf_bytes
from omni_bi.services import Services
from vernier_contracts.reports_v2 import BlockDiff, RichVizSpec, VizType
from vernier_harness.llm import HarnessLLMResponse
from vernier_harness.report_reconciler import reconcile_for_commit


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        yield c


async def _seed_rich_report_with_evidence(
    services: Services, project_id: str = "prj_default"
) -> tuple[Dataset, Document, LivingReport, Run]:
    now = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    ds = Dataset(
        id=new_id("ds"),
        name="municipal_contracts",
        source_plugin="local_dataset",
        source_uri="file:///contracts.csv",
        blob_hash="abc123def4567890",
        row_count=2,
        columns=[
            ColumnProfile(name="vendor", dtype="VARCHAR", null_pct=0.0, distinct_count=2),
            ColumnProfile(name="amount_usd", dtype="DOUBLE", null_pct=0.0, distinct_count=2),
        ],
        active_snapshot_path="snp_contracts_v1",
        ingested_at=now,
    )
    await services.store.add_dataset(ds, project_id=project_id)

    doc = Document(
        id=new_id("doc"),
        source_plugin="web_url",
        source_uri="https://example.org/registry/apex-civic",
        title="Corporate Registry Extract",
        content_md="Apex Civic Works shares Director Jane Doe with Northstar Supply.",
        content_hash="9876543210fedcba",
        published_at=now,
        ingested_at=now,
        metadata={"page_count": 3, "page": 2},
    )
    await services.store.add_document(doc, project_id=project_id)

    thread = await services.store.create_thread("Procurement Audit", project_id=project_id)
    run = Run(
        id=new_id("run"),
        thread_id=thread.id,
        project_id=project_id,
        prompt="Audit municipal single-bid contracts",
        status="completed",
        created_at=now,
        updated_at=now,
    )
    await services.store.create_run(run)

    # Exercise remote-Harness provenance harvesting with minimal seed.
    prov = await harvest_provenance_from_tool_outputs(
        services.store,
        project_id,
        seed=None,
        sql_results=[
            {
                "sql": "SELECT vendor, amount_usd FROM municipal_contracts ORDER BY amount_usd DESC",
                "columns": ["vendor", "amount_usd"],
                "rows": [["Apex Civic Works", 98500], ["Northstar Supply", 94200]],
                "row_count": 2,
                "truncated": False,
                "snapshot_id": ds.active_snapshot_path,
                "datasets": [{"id": ds.id, "name": ds.name, "snapshot_id": ds.active_snapshot_path}],
            }
        ],
        doc_snippets=[
            {
                "doc_id": doc.id,
                "title": doc.title,
                "source_uri": doc.source_uri,
                "snippet": "Apex Civic Works shares Director Jane Doe with Northstar Supply.",
            }
        ],
        verified_ids={ds.id, doc.id},
    )
    assert prov.sql_queries and "municipal_contracts" in prov.sql_queries[0]
    assert prov.rows_analyzed == 2
    assert prov.total_rows == 2
    assert len(prov.passages) == 2
    await services.store.update_run(run.id, status="completed", final_answer="Audit done.", provenance=prov)

    rv = RichVizSpec(
        viz_id="rv_spend_bar",
        viz_type="bar",
        title="Awarded Spend by Vendor",
        data=[
            {"vendor": "Apex Civic Works", "amount_usd": 98500},
            {"vendor": "Northstar Supply", "amount_usd": 94200},
        ],
        encoding={"x": "vendor", "y": "amount_usd"},
        backing_sql="SELECT vendor, amount_usd FROM municipal_contracts ORDER BY amount_usd DESC",
        snapshot_id=ds.active_snapshot_path,
        source_ids=[ds.id],
    )
    report = LivingReport(
        report_id=new_id("rpt"),
        project_id=project_id,
        title="Procurement Dossier",
        subject="Municipal Contracts",
        pack_id="general",
        version=1,
        covered_facets=["Spend", "Connections"],
        blocks=[
            ReportBlock(
                block_id="exec_summary",
                slot_id="exec_summary",
                kind=BlockKind.EXECUTIVE_SUMMARY,
                title="Executive Summary",
                order=0,
                payload={"markdown": "Two vendors won single-bid contracts near $100k."},
                source_ids=[ds.id, doc.id],
                updated_in_version=1,
            ),
            ReportBlock(
                block_id="visual_analysis",
                slot_id="visual_analysis",
                kind=BlockKind.CHART,
                title="Spend Distribution",
                order=1,
                payload={},
                rich_viz_specs=[rv],
                source_ids=[ds.id],
                updated_in_version=1,
            ),
        ],
        updated_at=now,
    )
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id=report.report_id, project_id=project_id)
    diff = compute_report_diff(None, report, run_id=run.id)
    await services.store.save_report_with_blueprint_and_diff(
        report, bp, diff, changed_block_ids=["exec_summary", "visual_analysis"], run_id=run.id
    )
    return ds, doc, report, run


def test_all_27_viz_types_render_valid_svg_and_png() -> None:
    viz_types = get_args(VizType)
    assert len(viz_types) == 27
    sample_rows = [
        {"category": "A", "x": 1, "y": 2, "size": 5, "source": "City", "target": "Apex", "value": 120, "lat": 40.7, "lon": -74.0, "start": "2026-01-01", "end": "2026-02-01", "min": 1, "q1": 2, "median": 3, "q3": 4, "max": 5, "label": "Spend", "target_val": 140},
        {"category": "B", "x": 3, "y": 5, "size": 9, "source": "City", "target": "Northstar", "value": -40, "lat": 51.5, "lon": -0.1, "start": "2026-01-15", "end": "2026-03-01", "min": 2, "q1": 3, "median": 5, "q3": 6, "max": 8, "label": "Bids", "target_val": 50},
    ]
    for vt in viz_types:
        spec = RichVizSpec(
            viz_id=f"rv_{vt}",
            viz_type=vt,
            title=f"Chart <{vt}>",
            data=sample_rows,
            source_ids=["ds_1"],
        )
        svg = render_rich_viz_svg(spec)
        assert "<svg" in svg and "<script" not in svg.lower()
        ET.fromstring(svg)  # Strictly valid XML

    # Verify PNG rasterization works via CairoSVG.
    png = svg_to_png_bytes(
        render_rich_viz_svg(
            RichVizSpec(viz_id="rv_p", viz_type="bar", title="PNG Check", data=sample_rows, encoding={"x": "category", "y": "value"})
        )
    )
    assert png.startswith(b"\x89PNG")


def test_views_to_rich_viz_specs_preserves_multi_dataset_snapshot_id() -> None:
    view = ViewSpec(
        id="viz_123456789012",
        run_id="run_1",
        kind="chart",
        title="Spend",
        spec={"categories": ["A", "B"], "series": [{"name": "Total", "type": "bar", "data": [10, 20]}]},
        source_ids=["ds_join"],
        created_at=utcnow(),
    )
    specs = views_to_rich_viz_specs(
        [view],
        sql_results=[
            {
                "sql": "SELECT * FROM other_tbl",
                "snapshot_id": "snp_other",
                "datasets": [{"id": "ds_other", "snapshot_id": "snp_other"}],
            },
            {
                "sql": "SELECT a, b FROM joined_tbl",
                "datasets": [{"id": "ds_join", "snapshot_id": "snp_join_v3"}],
            },
        ],
    )
    assert len(specs) == 1
    assert specs[0].backing_sql == "SELECT a, b FROM joined_tbl"
    assert specs[0].snapshot_id == "snp_join_v3"


async def test_consecutive_locked_suggestions_merge_without_overwriting(seeded: Services) -> None:
    now = utcnow()
    report = LivingReport(
        report_id=new_id("rpt"),
        project_id="prj_default",
        title="Locked Brief",
        subject="Vendors",
        version=1,
        blocks=[
            ReportBlock(
                block_id="pros_cons",
                slot_id="strengths_and_risks",
                kind=BlockKind.PROS_CONS,
                title="Strengths & Risks",
                order=0,
                locked=True,
                payload={"pros": [], "cons": [{"text": "Initial risk"}]},
                updated_in_version=1,
            )
        ],
        updated_at=now,
    )
    bp = build_default_blueprint(BUILTIN_PACKS[0], report_id=report.report_id, project_id="prj_default")
    await seeded.store.save_report_with_blueprint_and_diff(
        report, bp, None, changed_block_ids=["pros_cons"]
    )

    d1 = compute_report_diff(
        report,
        report,
        run_id="run_a",
        locked_suggestions=[
            BlockDiff(
                slot_id="strengths_and_risks",
                block_id="pros_cons",
                title="Strengths & Risks",
                change_type="locked_suggestion",
                after_excerpt="First run risk",
                new_source_ids=["doc_1"],
                proposed_payload={"cons": [{"text": "First run risk"}]},
                why_changed="Run A found concentration risk.",
                status="pending",
            )
        ],
    )
    await seeded.store.save_report_with_blueprint_and_diff(report, bp, d1, changed_block_ids=[])

    d2 = compute_report_diff(
        report,
        report,
        run_id="run_b",
        locked_suggestions=[
            BlockDiff(
                slot_id="strengths_and_risks",
                block_id="pros_cons",
                title="Strengths & Risks",
                change_type="locked_suggestion",
                after_excerpt="Second run risk",
                new_source_ids=["doc_2"],
                proposed_payload={"cons": [{"text": "Second run risk"}]},
                why_changed="Run B found bid rotation risk.",
                status="pending",
            )
        ],
    )
    await seeded.store.save_report_with_blueprint_and_diff(report, bp, d2, changed_block_ids=[])

    merged = await seeded.store.get_report_version_diff(report.report_id, 1, 1)
    assert merged is not None
    assert len(merged.block_diffs) == 1
    bd = merged.block_diffs[0]
    assert set(bd.new_source_ids) == {"doc_1", "doc_2"}
    assert "First run risk" in (bd.after_excerpt or "")
    assert "Second run risk" in (bd.after_excerpt or "")
    cons_texts = [c["text"] for c in (bd.proposed_payload or {}).get("cons", [])]
    assert "First run risk" in cons_texts and "Second run risk" in cons_texts


async def test_dynamic_blueprint_add_slot_under_cap_and_blocked_at_cap() -> None:
    class _RouterStubLLM:
        model = "stub"

        def __init__(self, json_reply: str) -> None:
            self._reply = json_reply

        async def chat(self, messages, tools=None, **kwargs):
            return HarnessLLMResponse(content=self._reply, tool_calls=[], prompt_tokens=10, completion_tokens=10)

    bp_open = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_dyn", project_id="prj_1", max_slots=8)
    stub_add = _RouterStubLLM(
        '{"slot_id": "environmental_impact", "reason": "Orthogonal ESG findings", '
        '"evolution_patch": {"op": "add_slot", "slot": {"slot_id": "environmental_impact", '
        '"title": "Environmental Impact", "purpose": "Emissions and sustainability metrics.", '
        '"allowed_block_kinds": ["narrative_section", "chart"]}, "reason": "Orthogonal ESG dimension"}}'
    )
    bundle = await reconcile_for_commit(
        blueprint=bp_open.model_dump(mode="json"),
        prompt="Analyze Scope 2 emissions",
        answer="Emissions dropped 14% YoY.",
        sql_results=[],
        observed_ids=set(),
        llm=stub_add,  # type: ignore[arg-type]
    )
    assert bundle is not None
    assert len(bundle.evolution_patches) == 1
    assert bundle.evolution_patches[0].op == "add_slot"
    assert any(u.slot_id == "environmental_impact" for u in bundle.slot_updates)

    # At max_slots cap, add_slot must be rejected cleanly and fall back to existing slot.
    bp_full = build_default_blueprint(BUILTIN_PACKS[0], report_id="rpt_full", project_id="prj_1", max_slots=len(bp_open.slots))
    bundle_full = await reconcile_for_commit(
        blueprint=bp_full.model_dump(mode="json"),
        prompt="Analyze Scope 2 emissions",
        answer="Emissions dropped 14% YoY.",
        sql_results=[],
        observed_ids=set(),
        llm=stub_add,  # type: ignore[arg-type]
    )
    assert bundle_full is not None
    assert bundle_full.evolution_patches == []
    assert all(u.slot_id in {s.slot_id for s in bp_full.slots} for u in bundle_full.slot_updates)


async def test_phase4_provenance_and_exports_md_html_pdf_docx_plus_isolation(
    client: httpx.AsyncClient, seeded: Services
) -> None:
    ds, doc, report, _run = await _seed_rich_report_with_evidence(seeded)

    # 1. Enriched block provenance includes narrative SQL (from Run.provenance), snapshot, and doc metadata.
    prov_resp = await client.get("/v1/projects/prj_default/report/blocks/exec_summary/provenance")
    assert prov_resp.status_code == 200
    prov = prov_resp.json()
    assert any("municipal_contracts" in q for q in prov["sql_queries"])
    assert prov["snapshots"][0]["snapshot_id"] == "snp_contracts_v1"
    assert prov["documents"][0]["ingested_at"] is not None
    assert prov["documents"][0]["content_hash"] == "9876543210fedcba"
    assert len(prov["version_runs"]) == 1

    # 2. Cross-tenant isolation: second project cannot access prj_default's block provenance or export.
    p2 = (await client.post("/v1/projects", json={"name": "Other Tenant"})).json()["id"]
    assert (await client.get(f"/v1/projects/{p2}/report/blocks/exec_summary/provenance")).status_code == 404
    assert (await client.post(f"/v1/projects/{p2}/report/export", json={"format": "pdf"})).status_code == 404

    # 3. HTML export renders inline SVG for rich_viz_specs + Fact-Check Appendix.
    html_resp = await client.post(
        "/v1/projects/prj_default/report/export",
        json={"format": "html", "include_fact_check_appendix": True},
    )
    assert html_resp.status_code == 200
    html_text = html_resp.text
    assert "<svg" in html_text
    assert "Fact-Check Appendix" in html_text
    assert "snp_contracts_v1" in html_text
    assert "municipal_contracts" in html_text

    # 4. Markdown export with appendix toggled ON vs OFF.
    md_on = (await client.post("/v1/projects/prj_default/report/export", json={"format": "markdown", "include_fact_check_appendix": True})).text
    md_off = (await client.post("/v1/projects/prj_default/report/export", json={"format": "markdown", "include_fact_check_appendix": False})).text
    assert "Fact-Check Appendix" in md_on and "snp_contracts_v1" in md_on
    assert "Fact-Check Appendix" not in md_off

    # 5. PDF export produces valid PDF containing report content + SQL + snapshot_id.
    pdf_resp = await client.post(
        "/v1/projects/prj_default/report/export",
        json={"format": "pdf", "include_fact_check_appendix": True},
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.headers["cache-control"] == "no-store"
    assert pdf_resp.content.startswith(b"%PDF-")
    pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_resp.content)).pages)
    assert "Procurement Dossier" in pdf_text
    assert "Fact-Check Appendix" in pdf_text
    assert "snp_contracts_v1" in pdf_text
    assert "municipal_contracts" in pdf_text

    pdf_no_app = (
        await client.post(
            "/v1/projects/prj_default/report/export",
            json={"format": "pdf", "include_fact_check_appendix": False},
        )
    ).content
    pdf_no_app_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_no_app)).pages)
    assert "Fact-Check Appendix" not in pdf_no_app_text

    # 6. DOCX export produces valid DOCX with embedded PNG chart & Fact-Check Appendix.
    docx_resp = await client.post(
        "/v1/projects/prj_default/report/export",
        json={"format": "docx", "include_fact_check_appendix": True},
    )
    assert docx_resp.status_code == 200
    assert "wordprocessingml.document" in docx_resp.headers["content-type"]
    with zipfile.ZipFile(io.BytesIO(docx_resp.content)) as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/") and n.endswith(".png")]
        assert media, "DOCX should embed rendered PNG chart media"
    parsed_docx = DocxDocument(io.BytesIO(docx_resp.content))
    all_text = "\n".join(p.text for p in parsed_docx.paragraphs)
    for tbl in parsed_docx.tables:
        for row in tbl.rows:
            all_text += "\n" + " ".join(c.text for c in row.cells)
    assert "Procurement Dossier" in all_text
    assert "Fact-Check Appendix" in all_text
    assert "snp_contracts_v1" in all_text
    assert "municipal_contracts" in all_text

    # Sanity check direct helpers match too.
    assert "Fact-Check Appendix" not in export_report_markdown(report)
    assert "<svg" in export_report_html(report)
    assert export_report_pdf(report).startswith(b"%PDF-")
    assert len(export_report_docx(report)) > 1000
    assert ds.id in html_text and doc.id in html_text

    # Audit trail records authenticated principal (not hardcoded "viewer").
    events = await seeded.store.list_audit_events(limit=50)
    export_events = [e for e in events if e.action == "report.exported"]
    assert export_events, "expected report.exported audit events"
    assert all(e.actor_id != "viewer" and e.actor_role != "viewer" for e in export_events)


def test_pdf_ssrf_and_lfi_fetcher_blocked() -> None:
    evil = (
        '<html><body>'
        '<img src="file:///etc/passwd">'
        '<img src="http://169.254.169.254/latest/meta-data/">'
        '<p>Safe text only</p></body></html>'
    )
    # WeasyPrint invokes url_fetcher, catches the raised ValueError cleanly, and NEVER reads files or network.
    pdf = render_html_to_pdf_bytes(evil)
    assert pdf.startswith(b"%PDF-")
    extracted = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages)
    assert "root:" not in extracted
    assert "Safe text only" in extracted


async def test_export_report_decision_action_pdf_and_docx_with_appendix(
    seeded: Services, tmp_path: Path
) -> None:
    ds, doc, _report, run = await _seed_rich_report_with_evidence(seeded)
    dec = Decision(
        id=new_id("dec"),
        project_id="prj_default",
        run_id=run.id,
        title="Suspend Single-Bid Awards",
        recommendation="Freeze awards above $90k pending director conflict audit.",
        rationale="Two linked vendors won single-bid awards near $100k.",
        confidence="high",
        options=[DecisionOption(label="Pause", pros=["Limits exposure"], cons=["Slows procurement"])],
        assumptions=["Registry extract is current"],
        evidence_ids=[ds.id, doc.id],
        created_at=utcnow(),
    )
    await seeded.store.add_decision(dec)

    action = ExportReportAction()
    ctx = seeded.context(run_id=run.id, project_id="prj_default")
    ctx.settings.omni_data_dir = tmp_path

    res_pdf = await action.execute(
        ctx, ExportReportInput(decision_id=dec.id, format="pdf", include_fact_check_appendix=True)
    )
    assert res_pdf.ok
    pdf_bytes = await asyncio.to_thread(Path(res_pdf.data["path"]).read_bytes)
    assert pdf_bytes.startswith(b"%PDF-")
    pdf_text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
    assert "Fact-Check Appendix" in pdf_text
    assert "snp_contracts_v1" in pdf_text

    res_docx = await action.execute(
        ctx, ExportReportInput(decision_id=dec.id, format="docx", include_fact_check_appendix=True)
    )
    assert res_docx.ok
    docx_bytes = await asyncio.to_thread(Path(res_docx.data["path"]).read_bytes)
    d = DocxDocument(io.BytesIO(docx_bytes))
    text = "\n".join(p.text for p in d.paragraphs)
    assert "Suspend Single-Bid Awards" in text
    assert "Fact-Check Appendix" in text
