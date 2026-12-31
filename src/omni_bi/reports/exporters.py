"""Server-side PDF (WeasyPrint, zero-egress) and DOCX (`python-docx`, 2x PNG charts) exporters."""

from __future__ import annotations

import html
import io
import re
from typing import Any

from omni_bi.models import Decision
from omni_bi.reports.chart_svg import (
    render_legacy_chart_svg,
    render_rich_viz_svg,
    svg_to_png_bytes,
)
from omni_bi.reports.fact_check import FactCheckAppendix
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from omni_bi.reports.patcher import _item_text, export_report_html, render_appendix_html


def render_html_to_pdf_bytes(document_html: str) -> bytes:
    """Compile self-contained HTML (+ inline SVGs) into PDF bytes strictly offline in memory."""
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    class _DenyAllURLFetcher(URLFetcher):
        """Block ALL network, file://, and external fetches during PDF rendering (SSRF/LFI guard)."""

        def __init__(self) -> None:
            super().__init__(allowed_protocols=(), allow_redirects=False, fail_on_errors=False)

        def fetch(self, url: str, headers: dict[str, str] | None = None) -> Any:
            raise ValueError(f"external or file fetch blocked during report export: {url[:80]!r}")

    pdf = HTML(string=document_html, url_fetcher=_DenyAllURLFetcher()).write_pdf()
    if pdf is None:
        raise RuntimeError("WeasyPrint returned empty PDF bytes")
    return bytes(pdf)


def export_report_pdf(
    report: LivingReport,
    *,
    appendix: FactCheckAppendix | None = None,
    max_chart_rows: int = 100,
) -> bytes:
    """Render a `LivingReport` (+ optional Fact-Check Appendix) to PDF bytes offline."""
    doc_html = export_report_html(
        report,
        appendix=appendix,
        for_pdf=True,
        max_chart_rows=max_chart_rows,
    )
    return render_html_to_pdf_bytes(doc_html)


def _add_styled_code_box(doc: Any, text: str) -> None:
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Pt

    para = doc.add_paragraph()
    para.paragraph_format.space_before = Pt(3)
    para.paragraph_format.space_after = Pt(6)
    ppr = para._p.get_or_add_pPr()
    ppr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F6F8FA"/>'))
    borders: Any = OxmlElement("w:pBdr")
    for side in ("top", "left", "bottom", "right"):
        edge = OxmlElement(f"w:{side}")
        edge.set(qn("w:val"), "single")
        edge.set(qn("w:sz"), "4")
        edge.set(qn("w:space"), "4")
        edge.set(qn("w:color"), "D8DEE4")
        borders.append(edge)
    ppr.append(borders)
    run = para.add_run(text)
    run.font.name = "DejaVu Sans Mono"
    run.font.size = Pt(8.5)


def _add_markdown_paragraphs(doc: Any, text: str) -> None:
    """Render simple Markdown paragraphs, bullet items, and `**bold**` spans into a DOCX."""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("- ", "* ", "• ")):
            para = doc.add_paragraph(style="List Bullet")
            content = line[2:].strip()
        elif re.match(r"^#{1,4}\s+", line):
            level = min(4, len(line) - len(line.lstrip("#")))
            heading = re.sub(r"^#{1,4}\s+", "", line)
            doc.add_heading(heading, level=min(4, level + 1))
            continue
        else:
            para = doc.add_paragraph()
            content = line
        # Split on **bold** segments safely.
        for idx, segment in enumerate(re.split(r"\*\*(.+?)\*\*", content)):
            if not segment:
                continue
            run = para.add_run(segment)
            if idx % 2 == 1:
                run.bold = True


def _add_table(doc: Any, headers: list[str], rows: list[list[str]]) -> None:
    if not headers:
        return
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = ""
        run = cell.paragraphs[0].add_run(h)
        run.bold = True
    for row in rows[:80]:
        cells = table.add_row().cells
        for i in range(len(headers)):
            cells[i].text = row[i] if i < len(row) else "—"


def _embed_svg_png(doc: Any, svg: str, caption: str) -> None:
    from docx.shared import Inches, Pt

    png_bytes = svg_to_png_bytes(svg, scale=2)
    doc.add_picture(io.BytesIO(png_bytes), width=Inches(6.2))
    cap_p = doc.add_paragraph()
    cap_run = cap_p.add_run(caption)
    cap_run.italic = True
    cap_run.font.size = Pt(8)


def _append_docx_appendix(doc: Any, appendix: FactCheckAppendix) -> None:
    doc.add_page_break()
    doc.add_heading(appendix.title, level=1)
    if appendix.latest_diff_summary:
        p = doc.add_paragraph()
        r = p.add_run("Latest Change Summary: ")
        r.bold = True
        p.add_run(appendix.latest_diff_summary)
    if appendix.uncertainty_flags:
        p = doc.add_paragraph()
        r = p.add_run("Coverage & Caveat Flags: ")
        r.bold = True
        p.add_run(", ".join(appendix.uncertainty_flags))
    if appendix.runs:
        doc.add_heading("Run Lineage", level=2)
        _add_table(
            doc,
            ["Version", "Run ID", "Prompt", "Rows", "Sampled"],
            [
                [
                    f"v{r.version}" if r.version is not None else "—",
                    r.run_id,
                    r.prompt[:120],
                    f"{r.rows_analyzed}/{r.total_rows}"
                    if r.rows_analyzed is not None or r.total_rows is not None
                    else "—",
                    "Yes" if r.sampled else "No",
                ]
                for r in appendix.runs
            ],
        )
    if appendix.queries:
        doc.add_heading("SQL Queries & Backing Snapshots", level=2)
        for idx, q in enumerate(appendix.queries, 1):
            bits: list[str] = []
            if q.snapshot_id:
                bits.append(f"Snapshot: {q.snapshot_id}")
            if q.source_ids:
                bits.append(f"Sources: {', '.join(q.source_ids)}")
            if q.sections:
                bits.append(f"Sections: {', '.join(q.sections)}")
            p = doc.add_paragraph()
            r = p.add_run(f"Query {idx}")
            r.bold = True
            if bits:
                p.add_run(" — " + " · ".join(bits))
            _add_styled_code_box(doc, q.sql)
    if appendix.citations:
        doc.add_heading("Cited Sources & Archived Excerpts", level=2)
        _add_table(
            doc,
            ["ID", "Kind", "Title", "Snapshot / Hash", "Source URL", "Fetched (UTC)", "Sections"],
            [
                [
                    c.citation_id,
                    c.kind,
                    c.title,
                    c.snapshot_id or (c.content_hash[:12] if c.content_hash else "—"),
                    c.source_uri or "—",
                    c.ingested_at or "—",
                    ", ".join(c.sections) or "—",
                ]
                for c in appendix.citations
            ],
        )
        for c in appendix.citations:
            if c.excerpt:
                p = doc.add_paragraph()
                r = p.add_run(f"{c.citation_id} ({c.title}): ")
                r.bold = True
                p.add_run(c.excerpt.strip().replace("\n", " ")[:400])
    if not appendix.queries and not appendix.citations and not appendix.runs:
        doc.add_paragraph("No SQL queries, snapshots, or cited sources recorded for this version.")


def _render_docx_block(doc: Any, block: ReportBlock, *, max_chart_rows: int) -> None:
    from docx.shared import Pt

    doc.add_heading(block.title, level=2)
    p = block.payload
    if block.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        body = str(p.get("markdown") or p.get("summary") or p.get("text") or "").strip()
        if body:
            _add_markdown_paragraphs(doc, body)
    elif block.kind == BlockKind.KPI_STRIP:
        items = [i for i in (p.get("items") or []) if isinstance(i, dict)]
        if items:
            _add_table(
                doc,
                ["Metric", "Value", "Note"],
                [
                    [
                        str(i.get("label") or ""),
                        str(i.get("value") or ""),
                        str(i.get("delta_label") or i.get("meaning") or ""),
                    ]
                    for i in items
                ],
            )
    elif block.kind == BlockKind.COMPARISON_MATRIX:
        entities = [str(e) for e in (p.get("entities") or [])]
        for grp in p.get("groups") or []:
            if not isinstance(grp, dict):
                continue
            doc.add_heading(str(grp.get("group") or "Comparison"), level=3)
            if entities:
                rows = [
                    [
                        str(r.get("label") or ""),
                        *("—" if v is None else str(v) for v in (r.get("values") or [])),
                    ]
                    for r in (grp.get("rows") or [])
                    if isinstance(r, dict)
                ]
                _add_table(doc, ["Attribute", *entities], rows)
    elif block.kind == BlockKind.CHART and not block.rich_viz_specs:
        legacy_svg = render_legacy_chart_svg(block.title, p)
        if legacy_svg:
            _embed_svg_png(doc, legacy_svg, f"Chart: {block.title}")
        elif p.get("summary"):
            doc.add_paragraph(str(p["summary"]))
    elif block.kind == BlockKind.PROS_CONS:
        pros = [_item_text(x) for x in (p.get("pros") or p.get("strengths") or []) if _item_text(x)]
        cons = [_item_text(x) for x in (p.get("cons") or p.get("risks") or []) if _item_text(x)]
        max_len = max(len(pros), len(cons), 1)
        _add_table(
            doc,
            ["Strengths", "Risks & Cons"],
            [
                [pros[i] if i < len(pros) else "", cons[i] if i < len(cons) else ""]
                for i in range(max_len)
            ],
        )
    elif block.kind == BlockKind.ONTOLOGY_SNAPSHOT:
        for node in p.get("nodes") or []:
            if isinstance(node, dict):
                para = doc.add_paragraph(style="List Bullet")
                r = para.add_run(str(node.get("label") or ""))
                r.bold = True
                para.add_run(f" ({node.get('entity_type') or 'Entity'})")

    visible_specs = (
        [rv for rv in block.rich_viz_specs if rv.viz_type != "kpi_sparkline_grid"]
        if block.kind == BlockKind.KPI_STRIP
        else [rv for rv in block.rich_viz_specs if rv.viz_type != "comparison_matrix"]
        if block.kind == BlockKind.COMPARISON_MATRIX
        else list(block.rich_viz_specs)
    )
    for rv in visible_specs:
        svg = render_rich_viz_svg(rv, max_rows=max_chart_rows)
        cap_bits = [f"{rv.title} ({rv.viz_type})"]
        if rv.snapshot_id:
            cap_bits.append(f"snapshot: {rv.snapshot_id}")
        if rv.source_ids:
            cap_bits.append(f"sources: {', '.join(rv.source_ids)}")
        _embed_svg_png(doc, svg, " · ".join(cap_bits))

    meta = [f"Updated in v{block.updated_in_version}"]
    if block.source_ids:
        meta.append(f"Sources: {', '.join(block.source_ids)}")
    mp = doc.add_paragraph()
    mr = mp.add_run(" · ".join(meta))
    mr.font.size = Pt(8)
    mr.italic = True


def export_report_docx(
    report: LivingReport,
    *,
    appendix: FactCheckAppendix | None = None,
    max_chart_rows: int = 100,
) -> bytes:
    """Render a `LivingReport` (+ embedded 2x PNG charts & optional Fact-Check Appendix) to DOCX bytes."""
    from docx import Document as DocxDocument
    from docx.shared import Inches

    doc = DocxDocument()
    for section in doc.sections:
        section.left_margin = Inches(0.8)
        section.right_margin = Inches(0.8)
        section.top_margin = Inches(0.75)
        section.bottom_margin = Inches(0.75)

    doc.add_heading(report.title, level=0)
    meta = doc.add_paragraph()
    meta.add_run(
        f"Subject: {report.subject} · Pack: {report.pack_id} · "
        f"Version: v{report.version} · Updated: {report.updated_at:%Y-%m-%d %H:%M} UTC"
    ).italic = True
    if report.covered_facets:
        fp = doc.add_paragraph()
        fp.add_run("Covered facets: ").bold = True
        fp.add_run(", ".join(report.covered_facets))

    for block in sorted(report.blocks, key=lambda b: b.order):
        _render_docx_block(doc, block, max_chart_rows=max_chart_rows)

    if appendix is not None:
        _append_docx_appendix(doc, appendix)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_decision_html(
    decision: Decision,
    *,
    appendix: FactCheckAppendix | None = None,
    for_pdf: bool = False,
) -> str:
    """Render an HITL-exported `Decision` brief to styled XSS-safe HTML (+ optional appendix)."""
    esc = html.escape
    opts_html = ""
    if decision.options:
        items = "".join(
            f"<li><strong>{esc(o.label)}</strong> — pros: {esc('; '.join(o.pros) or 'n/a')}; cons: {esc('; '.join(o.cons) or 'n/a')}</li>"
            for o in decision.options
        )
        opts_html = f'<section class="block"><h2>Options</h2><ul>{items}</ul></section>'
    assump_html = ""
    if decision.assumptions:
        items = "".join(f"<li>{esc(a)}</li>" for a in decision.assumptions)
        assump_html = f'<section class="block"><h2>Assumptions</h2><ul>{items}</ul></section>'
    appendix_html = render_appendix_html(appendix) if appendix is not None else ""
    safe_title_css = (
        decision.title.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )
    page_css = (
        f'@page {{ size: A4; margin: 18mm 14mm; @top-left {{ content: "{safe_title_css}"; font-size: 8pt; color: #57606a; }} '
        '@bottom-right { content: "Page " counter(page) " of " counter(pages); font-size: 8pt; color: #57606a; } } '
        ".appendix { break-before: page; page-break-before: always; }"
        if for_pdf
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(decision.title)}</title>
<style>
  body {{ font-family: "Liberation Sans", "DejaVu Sans", system-ui, sans-serif; color: #1a1f24; padding: 24px; line-height: 1.5; }}
  header {{ border-bottom: 2px solid #0f766e; padding-bottom: 10px; margin-bottom: 16px; }}
  .block {{ border: 1px solid #d8dee4; border-radius: 8px; padding: 14px 16px; margin-bottom: 12px; background: #fff; }}
  .meta {{ color: #57606a; font-size: 0.88rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; margin: 8px 0; }}
  th, td {{ border-bottom: 1px solid #e5e9ee; padding: 6px 8px; text-align: left; vertical-align: top; }}
  th {{ background: #f6f8fa; color: #57606a; }}
  .sql-box {{ background: #f6f8fa; border: 1px solid #d8dee4; border-radius: 6px; padding: 8px; font-family: "DejaVu Sans Mono", monospace; font-size: 0.78rem; white-space: pre-wrap; }}
  .excerpt {{ border-left: 3px solid #0f766e; padding: 6px 10px; background: #f8fafc; font-size: 0.82rem; }}
  {page_css}
</style></head><body>
<header><h1>{esc(decision.title)}</h1>
<div class="meta">Decision {esc(decision.id)} &middot; Confidence: {esc(decision.confidence)} &middot; Recorded {esc(f"{decision.created_at:%Y-%m-%d %H:%M} UTC")}</div></header>
<section class="block"><h2>Recommendation</h2><p>{esc(decision.recommendation)}</p></section>
<section class="block"><h2>Rationale</h2><p>{esc(decision.rationale).replace(chr(10), "<br>")}</p></section>
{opts_html}{assump_html}{appendix_html}
</body></html>"""


def export_decision_docx(
    decision: Decision, *, appendix: FactCheckAppendix | None = None
) -> bytes:
    """Render an HITL-exported `Decision` brief (+ optional Fact-Check Appendix) to DOCX bytes."""
    from docx import Document as DocxDocument

    doc = DocxDocument()
    doc.add_heading(decision.title, level=0)
    meta_p = doc.add_paragraph()
    meta_p.add_run(
        f"Decision {decision.id} · Confidence: {decision.confidence} · "
        f"Recorded: {decision.created_at:%Y-%m-%d %H:%M} UTC"
    ).italic = True
    doc.add_heading("Recommendation", level=2)
    doc.add_paragraph(decision.recommendation)
    doc.add_heading("Rationale", level=2)
    _add_markdown_paragraphs(doc, decision.rationale)
    if decision.options:
        doc.add_heading("Options", level=2)
        _add_table(
            doc,
            ["Option", "Pros", "Cons"],
            [
                [o.label, "; ".join(o.pros) or "n/a", "; ".join(o.cons) or "n/a"]
                for o in decision.options
            ],
        )
    if decision.assumptions:
        doc.add_heading("Assumptions", level=2)
        for a in decision.assumptions:
            doc.add_paragraph(a, style="List Bullet")
    if appendix is not None:
        _append_docx_appendix(doc, appendix)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
