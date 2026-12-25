"""Deterministic LivingReport v1 builder, follow-up patch generator, and LLM JSON parser."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.harness.llm import extract_json_object
from omni_bi.models import Citation, ExecutionProvenance, ViewSpec, new_id, utcnow
from omni_bi.redact import redact_text
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock, ReportPatch

_BULLET_RE = re.compile(r"^\s*[-*•]\s+(.+?)\s*$")
_HEADING_RE = re.compile(r"^\s*#{1,4}\s+(.+?)\s*$")
_PRO_TERMS = ("strength", "pros", "advantage", "upside", "benefit", "strong", "positive", "outperform")
_CON_TERMS = ("risk", "cons", "drawback", "weakness", "caveat", "limitation", "tradeoff", "concern", "drop", "dip", "blocked", "stale")


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def _summary_lead(answer: str, max_chars: int = 420) -> str:
    paragraphs = [p.strip() for p in answer.strip().split("\n\n") if p.strip()]
    for para in paragraphs:
        if not para.startswith("#"):
            text = " ".join(para.split())
            return text if len(text) <= max_chars else text[: max_chars - 3].rstrip() + "..."
    flat = " ".join(answer.strip().split())
    return flat[:max_chars] or "Report synthesized from available workspace evidence."


def _extract_pros_cons(
    answer: str,
    citations: Sequence[Citation],
    provenance: ExecutionProvenance | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pros: list[dict[str, Any]] = []
    cons: list[dict[str, Any]] = []
    section: str | None = None
    citation_ids = [c.id for c in citations]

    for line in answer.splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            h_lower = heading.group(1).lower()
            if any(t in h_lower for t in ("pro", "strength", "advantage", "benefit")):
                section = "pro"
            elif any(t in h_lower for t in ("con", "risk", "caveat", "limitation", "drawback")):
                section = "con"
            else:
                section = None
            continue
        bullet = _BULLET_RE.match(line)
        if not bullet:
            continue
        text = bullet.group(1).strip()
        if not text:
            continue
        t_lower = text.lower()
        if section == "pro":
            pros.append({"text": text[:280], "source_ids": citation_ids[:4]})
        elif section == "con" or any(t in t_lower for t in _CON_TERMS):
            cons.append({"text": text[:280], "source_ids": citation_ids[:4]})
        elif any(t in t_lower for t in _PRO_TERMS):
            pros.append({"text": text[:280], "source_ids": citation_ids[:4]})

    if not pros and citations:
        top = ", ".join(c.title[:60] for c in citations[:2])
        pros.append(
            {
                "text": f"Backed by {len(citations)} verified source(s): {top}.",
                "source_ids": citation_ids[:4],
            }
        )
    if not cons and provenance is not None and provenance.uncertainty_flags:
        flags = ", ".join(f.replace("_", " ") for f in provenance.uncertainty_flags)
        cons.append(
            {
                "text": f"Evidence flags noted: {flags}.",
                "source_ids": citation_ids[:4],
            }
        )
    if not cons:
        cons.append(
            {
                "text": "Additional follow-up angles or fresher external sources may refine conclusions.",
                "source_ids": [],
            }
        )
    return pros[:6], cons[:6]


def _kpi_payload(
    views: Sequence[ViewSpec],
    sql_results: Sequence[dict[str, Any]],
    citations: Sequence[Citation],
    provenance: ExecutionProvenance | None,
) -> tuple[dict[str, Any], list[str]]:
    for view in views:
        if view.kind == "kpi_strip" and isinstance(view.spec.get("items"), list):
            return {"items": view.spec["items"]}, list(view.source_ids)

    for entry in reversed(sql_results):
        cols = entry.get("columns")
        rows = entry.get("rows")
        if (
            isinstance(cols, list)
            and 1 <= len(cols) <= 4
            and isinstance(rows, list)
            and len(rows) == 1
        ):
            from omni_bi.digest import fmt_number

            items = []
            for col, val in zip(cols, rows[0], strict=False):
                display = (
                    fmt_number(float(val))[:40]
                    if isinstance(val, int | float) and not isinstance(val, bool)
                    else str(val if val is not None else "—")[:40]
                )
                items.append({"label": str(col).replace("_", " ").title()[:80], "value": display})
            return {"items": items}, [str(s) for s in (entry.get("source_ids") or [])]

    items = [
        {"label": "Sources cited", "value": str(len(citations))},
        {"label": "Visuals built", "value": str(len(views))},
    ]
    if provenance is not None:
        if provenance.rows_analyzed is not None:
            items.append({"label": "Rows analyzed", "value": str(provenance.rows_analyzed)})
        flags = len(provenance.uncertainty_flags)
        items.append(
            {
                "label": "Evidence flags",
                "value": str(flags),
                "status": "warning" if flags else "positive",
            }
        )
    return {"items": items[:4]}, [c.id for c in citations]


def _primary_visual(views: Sequence[ViewSpec]) -> tuple[BlockKind, str, dict[str, Any], list[str]] | None:
    for kind in ("comparison_matrix", "chart"):
        for view in views:
            if view.kind == kind:
                block_kind = (
                    BlockKind.COMPARISON_MATRIX if kind == "comparison_matrix" else BlockKind.CHART
                )
                return block_kind, view.title or kind.replace("_", " ").title(), dict(view.spec), list(view.source_ids)
    return None


def _unique_block_id(base: str, existing_ids: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", base.lower()).strip("_")[:48] or "section"
    candidate, n = slug, 2
    while candidate in existing_ids:
        candidate, n = f"{slug[:44]}_{n}", n + 1
    return candidate


def _infer_title(query: str, views: Sequence[ViewSpec]) -> str:
    cleaned = redact_text(" ".join(query.strip().split()).rstrip("?.!"), 90)
    if cleaned:
        return cleaned
    for view in views:
        if view.title:
            return redact_text(view.title, 90)
    return "Living Intelligence Report"


def build_initial_report(
    *,
    project_id: str,
    query: str,
    answer: str,
    views: Sequence[ViewSpec] = (),
    sql_results: Sequence[dict[str, Any]] = (),
    doc_snippets: Sequence[dict[str, Any]] = (),
    citations: Sequence[Citation] = (),
    provenance: ExecutionProvenance | None = None,
    pack_id: str = "general",
    subject: str | None = None,
    covered_facets: Sequence[str] = (),
    now: datetime | None = None,
) -> LivingReport:
    """Synthesize a coordinated multi-block `LivingReport` v1 from a completed Turn 1 run."""
    doc_ids = [str(d.get("doc_id") or d.get("id") or "") for d in doc_snippets if isinstance(d, dict)]
    all_sources = _dedupe([*(c.id for c in citations), *doc_ids, *(s for v in views for s in v.source_ids)])
    title = _infer_title(query, views)
    resolved_subject = (subject or title)[:80]

    blocks: list[ReportBlock] = []
    blocks.append(
        ReportBlock(
            block_id="exec_summary",
            kind=BlockKind.EXECUTIVE_SUMMARY,
            title="Executive Summary",
            order=len(blocks),
            payload={"markdown": _summary_lead(answer), "citations": [c.id for c in citations]},
            source_ids=all_sources,
            updated_in_version=1,
        )
    )

    kpi_payload, kpi_sources = _kpi_payload(views, sql_results, citations, provenance)
    blocks.append(
        ReportBlock(
            block_id="kpi_strip",
            kind=BlockKind.KPI_STRIP,
            title="Key Metrics",
            order=len(blocks),
            payload=kpi_payload,
            source_ids=_dedupe(kpi_sources or all_sources),
            updated_in_version=1,
        )
    )

    visual = _primary_visual(views)
    if visual is not None:
        v_kind, v_title, v_spec, v_sources = visual
        blocks.append(
            ReportBlock(
                block_id="comparison_matrix" if v_kind == BlockKind.COMPARISON_MATRIX else "primary_chart",
                kind=v_kind,
                title=v_title,
                order=len(blocks),
                payload=v_spec,
                source_ids=_dedupe(v_sources or all_sources),
                updated_in_version=1,
            )
        )

    pros, cons = _extract_pros_cons(answer, citations, provenance)
    blocks.append(
        ReportBlock(
            block_id="pros_cons",
            kind=BlockKind.PROS_CONS,
            title="Strengths & Risks",
            order=len(blocks),
            payload={"pros": pros, "cons": cons},
            source_ids=all_sources,
            updated_in_version=1,
        )
    )

    blocks.append(
        ReportBlock(
            block_id="key_findings",
            kind=BlockKind.NARRATIVE_SECTION,
            title="Key Findings",
            order=len(blocks),
            payload={"markdown": answer.strip(), "citations": [c.id for c in citations]},
            source_ids=all_sources,
            updated_in_version=1,
        )
    )

    return LivingReport(
        report_id=new_id("rpt"),
        project_id=project_id,
        title=title,
        subject=resolved_subject,
        pack_id=pack_id,
        version=1,
        covered_facets=_dedupe(list(covered_facets)),
        blocks=blocks,
        updated_at=now or utcnow(),
    )


def build_followup_patches(
    existing: LivingReport,
    *,
    query: str,
    answer: str,
    views: Sequence[ViewSpec] = (),
    citations: Sequence[Citation] = (),
    provenance: ExecutionProvenance | None = None,
) -> list[ReportPatch]:
    """Produce 1-3 incremental `ReportPatch` operations without overwriting untouched blocks."""
    next_version = existing.version + 1
    existing_ids = {b.block_id for b in existing.blocks}
    source_ids = _dedupe([*(c.id for c in citations), *(s for v in views for s in v.source_ids)])
    patches: list[ReportPatch] = []

    visual = _primary_visual(views)
    if visual is not None:
        v_kind, v_title, v_spec, v_sources = visual
        bid = _unique_block_id(f"{v_kind.value}_v{next_version}", existing_ids)
        existing_ids.add(bid)
        patches.append(
            ReportPatch(
                op="append_block",
                block_id=bid,
                kind=v_kind,
                title=v_title,
                payload=v_spec,
                source_ids=_dedupe(v_sources or source_ids),
            )
        )

    pros_block = next((b for b in existing.blocks if b.block_id == "pros_cons"), None)
    if pros_block is not None and any(t in answer.lower() for t in (*_PRO_TERMS, *_CON_TERMS)):
        new_pros, new_cons = _extract_pros_cons(answer, citations, provenance)
        cur_pros = list(pros_block.payload.get("pros") or [])
        cur_cons = list(pros_block.payload.get("cons") or [])
        seen_pro = {str(x.get("text") if isinstance(x, dict) else x).strip().lower() for x in cur_pros}
        seen_con = {str(x.get("text") if isinstance(x, dict) else x).strip().lower() for x in cur_cons}
        added_pros = [x for x in new_pros if str(x["text"]).strip().lower() not in seen_pro]
        added_cons = [x for x in new_cons if str(x["text"]).strip().lower() not in seen_con]
        if added_pros or added_cons:
            patches.append(
                ReportPatch(
                    op="update_block",
                    block_id="pros_cons",
                    payload={
                        "pros": [*cur_pros, *added_pros][:10],
                        "cons": [*cur_cons, *added_cons][:10],
                    },
                    source_ids=source_ids,
                )
            )

    followup_id = _unique_block_id(f"followup_v{next_version}", existing_ids)
    section_title = redact_text(" ".join(query.strip().split()).rstrip("?.!"), 80) or f"Update v{next_version}"
    patches.append(
        ReportPatch(
            op="append_block",
            block_id=followup_id,
            kind=BlockKind.NARRATIVE_SECTION,
            title=section_title,
            payload={"markdown": answer.strip(), "citations": [c.id for c in citations]},
            source_ids=source_ids,
        )
    )
    return patches[:3]


def parse_llm_report_patches(raw_text: str, existing: LivingReport) -> list[ReportPatch]:
    """Validate optional LLM-emitted JSON `{"patches": [...]}`; returns `[]` on malformed output."""
    _ = existing
    try:
        extracted = extract_json_object(raw_text)
        data = json.loads(extracted)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    raw_patches = data.get("patches") if isinstance(data, dict) else None
    if not isinstance(raw_patches, list):
        return []
    valid: list[ReportPatch] = []
    for item in raw_patches[:6]:
        if not isinstance(item, dict):
            continue
        try:
            valid.append(ReportPatch.model_validate(item))
        except ValueError:
            continue
    return valid
