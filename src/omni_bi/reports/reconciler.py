"""Two-stage Blueprint-aware Living Report reconciler shared by Core RPC and in-process runs."""

from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.models import Citation, ExecutionProvenance, ViewSpec, new_id, utcnow
from omni_bi.plugins.packs import ResearchPack
from omni_bi.reports.blueprints import (
    apply_blueprint_evolution,
    build_default_blueprint,
    infer_blueprint_from_existing_report,
    map_block_to_slot_id,
    refresh_slot_summaries,
)
from omni_bi.reports.diff_engine import compute_report_diff
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from omni_bi.reports.patcher import _merge_comparison_matrix, _merge_pros_cons
from omni_bi.reports.synthesizer import (
    _extract_pros_cons,
    build_initial_report,
)
from vernier_contracts.reports_v2 import (
    BlockDiff,
    ReportBlueprint,
    ReportReconciliationBundle,
    ReportVersionDiff,
    RichVizSpec,
    SectionSlot,
    SlotUpdateProposal,
    TriggerReason,
)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"the", "and", "for", "with", "this", "that", "from", "what", "how", "are", "was"})


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 2 and t not in _STOP}


def _dedupe(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def _kind_from_str(raw: str) -> BlockKind:
    try:
        return BlockKind(raw)
    except ValueError:
        return BlockKind.NARRATIVE_SECTION


def _safe_excerpt(text: str, limit: int = 240) -> str:
    return " ".join((text or "").split())[:limit]


def _matching_sql_lineage(
    sql_results: Sequence[dict[str, Any]], source_ids: Sequence[str]
) -> tuple[str | None, str | None]:
    """Return `(backing_sql, snapshot_id)` best matching `source_ids` (or latest entry)."""
    wanted = set(source_ids)
    fallback_sql: str | None = None
    fallback_snap: str | None = None
    for entry in reversed(sql_results):
        if not isinstance(entry, dict):
            continue
        sql = str(entry.get("sql") or "").strip() or None
        snap = str(entry.get("snapshot_id") or "").strip() or None
        if not snap:
            for ds in entry.get("datasets") or []:
                if isinstance(ds, dict) and ds.get("snapshot_id"):
                    snap = str(ds["snapshot_id"]).strip() or None
                    if snap:
                        break
        if fallback_sql is None and sql:
            fallback_sql = sql
        if fallback_snap is None and snap:
            fallback_snap = snap
        entry_sids = {str(s) for s in (entry.get("source_ids") or [])}
        entry_sids |= {
            str(ds.get("id"))
            for ds in (entry.get("datasets") or [])
            if isinstance(ds, dict) and ds.get("id")
        }
        if wanted and entry_sids and (wanted & entry_sids):
            return (sql or fallback_sql), (snap or fallback_snap)
    return fallback_sql, fallback_snap


def views_to_rich_viz_specs(
    views: Sequence[ViewSpec],
    sql_results: Sequence[dict[str, Any]] = (),
    *,
    verified_source_ids: set[str] | None = None,
) -> list[RichVizSpec]:
    """Convert Core `ViewSpec` charts/matrices/KPIs + SQL rows into validated `RichVizSpec`s."""
    specs: list[RichVizSpec] = []

    for view in views:
        sids = [
            s for s in view.source_ids if verified_source_ids is None or s in verified_source_ids
        ]
        matched_sql, matched_snap = _matching_sql_lineage(sql_results, sids)
        if view.kind == "chart":
            opt = view.spec or {}
            if isinstance(opt.get("rich_viz"), dict):
                try:
                    rv = RichVizSpec.model_validate(opt["rich_viz"])
                    rv_sids = [
                        s for s in rv.source_ids if verified_source_ids is None or s in verified_source_ids
                    ] or sids
                    rv_sql, rv_snap = _matching_sql_lineage(sql_results, rv_sids)
                    specs.append(
                        rv.model_copy(
                            update={
                                "source_ids": rv_sids,
                                "backing_sql": rv.backing_sql or rv_sql or matched_sql,
                                "snapshot_id": rv.snapshot_id or rv_snap or matched_snap,
                            }
                        )
                    )
                    continue
                except Exception:
                    pass
            categories = list((opt.get("xAxis") or {}).get("data") or opt.get("categories") or [])
            raw_series = opt.get("series") or []
            if raw_series and isinstance(raw_series[0], dict):
                first_type = str(raw_series[0].get("type") or opt.get("chart_type") or "bar")
                if first_type == "line" and raw_series[0].get("areaStyle"):
                    viz_type = "stacked_area" if len(raw_series) > 1 and raw_series[0].get("stack") else "area"
                elif first_type == "line" and len(raw_series) > 1:
                    viz_type = "multi_line"
                elif first_type == "bar" and len(raw_series) > 1:
                    viz_type = "stacked_bar" if raw_series[0].get("stack") else "grouped_bar"
                elif first_type in ("line", "bar", "scatter"):
                    viz_type = first_type
                else:
                    viz_type = "bar"
                data_rows: list[dict[str, Any]] = []
                series_names: list[str] = []
                if categories:
                    for s in raw_series:
                        if isinstance(s, dict):
                            series_names.append(str(s.get("name") or "value"))
                    for i, cat in enumerate(categories):
                        row: dict[str, Any] = {"category": cat}
                        for s in raw_series:
                            if not isinstance(s, dict):
                                continue
                            vals = s.get("data") or s.get("values") or []
                            row[str(s.get("name") or "value")] = vals[i] if i < len(vals) else None
                        data_rows.append(row)
                specs.append(
                    RichVizSpec(
                        viz_id=f"rv_{view.id[-12:]}",
                        viz_type=viz_type,  # type: ignore[arg-type]
                        title=view.title or "Chart",
                        data=data_rows,
                        encoding={"x": "category", "y": series_names or ["value"]},
                        backing_sql=matched_sql,
                        snapshot_id=matched_snap,
                        source_ids=sids,
                    )
                )
        elif view.kind == "kpi_strip" and isinstance(view.spec.get("items"), list):
            specs.append(
                RichVizSpec(
                    viz_id=f"rv_{view.id[-12:]}",
                    viz_type="kpi_sparkline_grid",
                    title=view.title or "Key Metrics",
                    data=list(view.spec["items"]),
                    backing_sql=matched_sql,
                    snapshot_id=matched_snap,
                    source_ids=sids,
                )
            )
    return specs


def _score_slot_for_text(slot: SectionSlot, query_tokens: set[str], answer_tokens: set[str], target_kind: str) -> float:
    slot_tokens = _tokens(f"{slot.slot_id.replace('_', ' ')} {slot.title} {slot.purpose}")
    q_overlap = len(query_tokens & slot_tokens)
    a_overlap = len(answer_tokens & slot_tokens)
    score = q_overlap * 3.0 + a_overlap * 0.75
    if target_kind in slot.allowed_block_kinds:
        score += 1.5
    if target_kind == "pros_cons" and slot.slot_id == "strengths_and_risks":
        score += 4.0
    if target_kind == "chart" and "chart" in slot.allowed_block_kinds:
        score += 2.5
    if target_kind == "kpi_strip" and "kpi_strip" in slot.allowed_block_kinds:
        score += 5.0
    if target_kind == "comparison_matrix" and "comparison_matrix" in slot.allowed_block_kinds:
        score += 5.0
    return score


def _route_deterministically(
    blueprint: ReportBlueprint,
    *,
    query: str,
    answer: str,
    views: Sequence[ViewSpec],
    rich_viz_specs: Sequence[RichVizSpec],
    citations: Sequence[Citation],
    provenance: ExecutionProvenance | None,
    existing_blocks: Sequence[ReportBlock],
) -> list[SlotUpdateProposal]:
    """Deterministic Stage A+B routing when Harness did not attach LLM slot proposals."""
    slots = sorted(blueprint.slots, key=lambda s: s.order)
    if not slots:
        return []
    q_tokens = _tokens(query)
    a_tokens = _tokens(answer)
    all_sources = _dedupe([*(c.id for c in citations), *(s for v in views for s in v.source_ids)])
    proposals: list[SlotUpdateProposal] = []

    # 1. Chart / Matrix / KPI visuals route to their canonical visual slot.
    chart_viz = [rv for rv in rich_viz_specs if rv.viz_type != "kpi_sparkline_grid"]
    if chart_viz or any(v.kind in ("chart", "comparison_matrix") for v in views):
        has_matrix = any(v.kind == "comparison_matrix" for v in views)
        kind = "comparison_matrix" if has_matrix else "chart"
        best_slot = max(
            slots, key=lambda s: _score_slot_for_text(s, q_tokens, set(), kind)
        )
        matched_view = next((v for v in views if v.kind == kind), None)
        proposals.append(
            SlotUpdateProposal(
                slot_id=best_slot.slot_id,
                op="merge_into_slot" if best_slot.merge_policy == "merge_in_place" else best_slot.merge_policy,
                block_kind=kind,
                title=matched_view.title if matched_view and matched_view.title else best_slot.title,
                payload=dict(matched_view.spec) if matched_view else {},
                rich_viz_specs=chart_viz,
                source_ids=_dedupe([*(matched_view.source_ids if matched_view else []), *all_sources]),
                why_changed=f"Updated visual evidence for '{query[:80]}'.",
            )
        )

    # 2. Risk / Strength signal routes into strengths_and_risks slot.
    risk_terms = ("risk", "concentration", "drawback", "caveat", "strength", "advantage", "warning", "pros", "cons")
    risk_matched = False
    if any(t in f"{query} {answer}".lower() for t in risk_terms):
        risk_slot = next(
            (s for s in slots if "pros_cons" in s.allowed_block_kinds or s.slot_id == "strengths_and_risks"),
            None,
        )
        if risk_slot is not None:
            new_pros, new_cons = _extract_pros_cons(answer, citations, provenance)
            # Extract real prose sentences when the answer lacks markdown bullet markers.
            has_real_bullet = any(line.lstrip().startswith(("-", "*", "•")) for line in answer.splitlines())
            if not has_real_bullet and answer.strip():
                flat = " ".join(answer.strip().split())[:280]
                low_ans = flat.lower()
                is_con = any(w in low_ans for w in ("risk", "concentration", "drawback", "caveat", "warning", "con", "hedge", "single-supplier", "single-vendor"))
                is_pro = any(w in low_ans for w in ("strength", "advantage", "upside", "benefit", "strong", "positive"))
                c_ids = [c.id for c in citations][:4]
                if is_con:
                    new_cons = [{"text": flat, "source_ids": c_ids}]
                elif is_pro:
                    new_pros = [{"text": flat, "source_ids": c_ids}]
                else:
                    new_cons = [{"text": flat, "source_ids": c_ids}]
            if new_pros or new_cons:
                risk_matched = True
                proposals.append(
                    SlotUpdateProposal(
                        slot_id=risk_slot.slot_id,
                        op="merge_into_slot",
                        block_kind="pros_cons",
                        payload={"pros": new_pros, "cons": new_cons},
                        source_ids=all_sources,
                        why_changed=f"Merged strengths/risks from follow-up: {query[:80]}.",
                    )
                )

    # 3. Narrative answer routes into best matching narrative-capable slot
    # (preferring pure narrative slots like `key_findings` over `pros_cons` / `chart` slots
    # and never duplicating when the entire turn was a focused risk/strength question).
    if risk_matched and any(t in query.lower() for t in risk_terms) and len(answer.strip()) < 600:
        return proposals

    narrative_candidates = [
        s
        for s in slots
        if "narrative_section" in s.allowed_block_kinds
        and s.slot_id not in ("exec_summary", "key_metrics")
        and "pros_cons" not in s.allowed_block_kinds
    ] or [
        s
        for s in slots
        if "narrative_section" in s.allowed_block_kinds
        and s.slot_id not in ("exec_summary", "key_metrics")
    ] or [s for s in slots if s.slot_id != "key_metrics"] or slots
    # Prefer slots whose primary kind is narrative_section (avoids hijacking chart slots on ties).
    pure_narrative = [s for s in narrative_candidates if s.allowed_block_kinds and s.allowed_block_kinds[0] == "narrative_section"]
    used_ids = {p.slot_id for p in proposals if p.block_kind == "pros_cons"}
    base_pool = [s for s in narrative_candidates if s.slot_id not in used_ids] or narrative_candidates
    preferred_pool = [s for s in pure_narrative if s.slot_id not in used_ids] or base_pool
    best_narrative = max(
        preferred_pool,
        key=lambda s: _score_slot_for_text(s, q_tokens, a_tokens, "narrative_section"),
    )
    # Only skip narrative if it already went into the exact same slot as pros_cons and matches well.
    if not any(p.slot_id == best_narrative.slot_id and p.block_kind == "pros_cons" for p in proposals) or not any(
        b.slot_id == best_narrative.slot_id or b.block_id == best_narrative.slot_id for b in existing_blocks
    ):
        proposals.append(
            SlotUpdateProposal(
                slot_id=best_narrative.slot_id,
                op=best_narrative.merge_policy if best_narrative.merge_policy != "merge_in_place" else "merge_into_slot",
                block_kind="narrative_section",
                title=best_narrative.title,
                markdown=answer.strip(),
                source_ids=all_sources,
                why_changed=f"Integrated follow-up findings for '{query[:80]}'.",
            )
        )
    return proposals


def _merge_narrative_in_place(existing_md: str, incoming_md: str, *, op: str, version: int, query: str) -> str:
    old = existing_md.strip()
    new = incoming_md.strip()
    if not new:
        return old
    if not old or op == "replace":
        return new
    if new in old:
        return old
    heading = " ".join(query.strip().split()).rstrip("?.!")[:80] or f"Update v{version}"
    if op == "append_subpoint":
        return f"{old}\n\n- **v{version} ({heading}):** {new}"
    return f"{old}\n\n### Update (v{version}): {heading}\n\n{new}"


def _merge_kpis(existing: dict[str, Any], incoming: dict[str, Any], *, replace: bool) -> dict[str, Any]:
    if replace:
        return copy.deepcopy(incoming) if incoming.get("items") else copy.deepcopy(existing)
    old_items = [copy.deepcopy(i) for i in (existing.get("items") or []) if isinstance(i, dict)]
    by_label = {str(i.get("label") or "").strip().lower(): idx for idx, i in enumerate(old_items)}
    for item in incoming.get("items") or []:
        if not isinstance(item, dict) or not item.get("label"):
            continue
        key = str(item["label"]).strip().lower()
        if key in by_label:
            old_items[by_label[key]] = {**old_items[by_label[key]], **copy.deepcopy(item)}
        else:
            by_label[key] = len(old_items)
            old_items.append(copy.deepcopy(item))
    return {**copy.deepcopy(existing), "items": old_items}


_YEAR_RANGE_RE = re.compile(r"\b(?:19|20)\d{2}\s*[\u2013\u2014-]\s*(?:19|20)?\d{2,4}\b")
_YEAR_LABEL_RE = re.compile(r"\b(?:since|born|year|founded|president|tenure|established|date|died)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")
_KPI_COMPAT = ("bar", "horizontal_bar", "lollipop", "bullet")
_CHART_COMPAT = (
    "bar", "grouped_bar", "stacked_bar", "horizontal_bar", "lollipop", "bullet",
    "line", "multi_line", "area", "stacked_area", "step_line", "waterfall",
    "treemap", "sunburst", "funnel", "histogram",
)
_ONTOLOGY_BREAKDOWN_COMPAT = ("horizontal_bar", "bar", "lollipop", "treemap", "sunburst", "funnel")


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    match = _NUM_RE.search(str(value))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _normalize_kpi_unit(item: dict[str, Any]) -> tuple[str, float] | None:
    """Return `(canonical_unit, normalized_value)` or `None` for non-comparable values (years/ranges)."""
    label = str(item.get("label") or "").strip()
    raw_val_str = str(item.get("value") or "").strip()
    if not label or not raw_val_str:
        return None
    # Skip year ranges like "2014-2019" and explicit calendar years.
    if _YEAR_RANGE_RE.search(raw_val_str):
        return None
    num = _parse_float(raw_val_str)
    if num is None:
        raw_num = item.get("raw_value")
        num = float(raw_num) if isinstance(raw_num, int | float) and not isinstance(raw_num, bool) else None
    if num is None:
        return None
    low = raw_val_str.lower()
    if re.fullmatch(r"(?:19|20)\d{2}", raw_val_str) or (1900 <= num <= 2100 and _YEAR_LABEL_RE.search(label)):
        return None

    # Currency normalization (never mix USD, INR, counts, percentages, and years on one axis).
    if "$" in low or "usd" in low:
        if re.search(r"\b(?:b|bn|billion)\b", low) or re.search(r"\d(?:\.\d+)?b\b", low):
            return ("USD $M", round(num * 1000.0, 2))
        if re.search(r"\b(?:m|mn|million)\b", low) or re.search(r"\d(?:\.\d+)?m\b", low):
            return ("USD $M", round(num, 2))
        if re.search(r"\b(?:k|thousand)\b", low) or re.search(r"\d(?:\.\d+)?k\b", low):
            return ("USD $M", round(num / 1000.0, 4))
        return ("USD $M", round(num / 1_000_000.0, 4)) if abs(num) >= 100_000 else ("USD $", round(num, 2))

    if "₹" in low or "inr" in low or re.search(r"\brs\.?\b", low):
        if "crore" in low or re.search(r"\bcr\.?\b", low):
            return ("INR ₹ Cr", round(num, 2))
        if "lakh" in low or "lac" in low:
            return ("INR ₹ Cr", round(num / 100.0, 4))
        return ("INR ₹", round(num, 2))

    if "%" in low or "percent" in low:
        return ("%", round(num, 2))
    return ("count", round(num, 2))


def _pick_comparable_kpi_rows(items: Sequence[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]] | None:
    """Group KPI items by compatible unit and return the strongest comparable series (`>= 2` items)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        parsed = _normalize_kpi_unit(item)
        if parsed is None:
            continue
        unit, val = parsed
        groups.setdefault(unit, []).append({"label": str(item["label"]), "value": val})
    eligible = [(unit, rows) for unit, rows in groups.items() if len(rows) >= 2]
    if not eligible:
        return None
    priority = {"USD $M": 4, "USD $": 4, "INR ₹ Cr": 4, "INR ₹": 4, "%": 3, "count": 2}
    unit, rows = max(eligible, key=lambda pair: (priority.get(pair[0], 1), len(pair[1])))
    avg = round(sum(float(r["value"]) for r in rows) / len(rows), 2)
    return unit, [{**r, "target": avg} for r in rows]


def _build_ontology_network_viz(
    slot_id: str,
    ontology_nodes: Sequence[dict[str, Any]],
    ontology_edges: Sequence[dict[str, Any]],
    source_ids: Sequence[str],
) -> RichVizSpec | None:
    if not ontology_nodes or not ontology_edges:
        return None
    labels = {str(n.get("node_id") or ""): str(n.get("label") or n.get("node_id") or "") for n in ontology_nodes}
    links = [
        {
            "source": labels.get(str(e.get("source_node_id") or ""), str(e.get("source_node_id") or "")),
            "target": labels.get(str(e.get("target_node_id") or ""), str(e.get("target_node_id") or "")),
            "relation": str(e.get("relation") or "RELATED_TO"),
        }
        for e in ontology_edges[:30]
        if e.get("source_node_id") and e.get("target_node_id")
    ]
    if not links:
        return None
    onto_sources = sorted({str(e.get("source_id")) for e in ontology_edges if e.get("source_id")})[:10]
    return RichVizSpec(
        viz_id=f"rv_{slot_id}_network_graph",
        viz_type="network_graph",
        title="Entity Connections Graph",
        subtitle=f"{len(ontology_nodes)} entities · {len(links)} links extracted from evidence",
        data=links,
        encoding={"source": "source", "target": "target"},
        source_ids=list(source_ids) or onto_sources,
    )


def _build_ontology_breakdown_viz(
    slot_id: str,
    viz_type: str,
    ontology_nodes: Sequence[dict[str, Any]],
    source_ids: Sequence[str],
) -> RichVizSpec | None:
    if not ontology_nodes:
        return None
    counts: dict[str, int] = {}
    for node in ontology_nodes:
        et = str(node.get("entity_type") or "Entity").strip() or "Entity"
        counts[et] = counts.get(et, 0) + 1
    if len(counts) < 2:
        return None
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    rows = [{"category": k, "count": v} for k, v in ordered]
    enc = (
        {"name": "category", "value": "count"}
        if viz_type in ("treemap", "sunburst", "funnel")
        else {"x": "category", "y": "count"}
    )
    return RichVizSpec(
        viz_id=f"rv_{slot_id}_{viz_type}",
        viz_type=viz_type,  # type: ignore[arg-type]
        title=f"Extracted Entity Breakdown ({viz_type.replace('_', ' ').title()})",
        subtitle=f"Count of {len(ontology_nodes)} evidence-backed entities by type",
        data=rows,
        encoding=enc,
        source_ids=list(source_ids),
    )


def _derive_preferred_viz_for_block(
    block: ReportBlock,
    slot: SectionSlot | None,
    *,
    ontology_nodes: Sequence[dict[str, Any]] = (),
    ontology_edges: Sequence[dict[str, Any]] = (),
) -> list[RichVizSpec]:
    """Derive grounded `RichVizSpec` views honoring ALL compatible pinned `preferred_viz_types` (up to 3)."""
    if slot is None or not slot.preferred_viz_types:
        return []
    derived: list[RichVizSpec] = []
    preferred = list(slot.preferred_viz_types)

    if block.kind == BlockKind.KPI_STRIP:
        items = [i for i in (block.payload.get("items") or []) if isinstance(i, dict)]
        picked = _pick_comparable_kpi_rows(items)
        if picked is not None:
            unit, numeric_rows = picked
            for vt in preferred:
                if vt in _KPI_COMPAT and len(derived) < 3:
                    enc = (
                        {"x": "label", "y": "value", "target": "target"}
                        if vt == "bullet"
                        else {"x": "label", "y": "value"}
                    )
                    derived.append(
                        RichVizSpec(
                            viz_id=f"rv_{slot.slot_id}_{vt}",
                            viz_type=vt,  # type: ignore[arg-type]
                            title=f"{block.title} ({unit})",
                            subtitle="Reference marker shows group average" if vt == "bullet" else None,
                            data=numeric_rows,
                            encoding=enc,
                            source_ids=list(block.source_ids),
                        )
                    )

    if "network_graph" in preferred:
        net_spec = _build_ontology_network_viz(
            slot.slot_id, ontology_nodes, ontology_edges, block.source_ids
        )
        if net_spec is not None:
            derived.append(net_spec)

    if block.kind == BlockKind.CHART:
        existing_user_types = {
            v.viz_type
            for v in block.rich_viz_specs
            if not v.viz_id.startswith(f"rv_{slot.slot_id}_") or v.backing_sql
        }
        cats = list((block.payload.get("xAxis") or {}).get("data") or block.payload.get("categories") or [])
        series = [s for s in (block.payload.get("series") or []) if isinstance(s, dict)]
        if cats and series:
            series_names = [str(s.get("name") or "value") for s in series]
            rows: list[dict[str, Any]] = []
            for i, c in enumerate(cats):
                row: dict[str, Any] = {"category": c}
                for s in series:
                    vals = s.get("data") or s.get("values") or []
                    row[str(s.get("name") or "value")] = vals[i] if i < len(vals) else None
                rows.append(row)
            for vt in preferred:
                if vt in _CHART_COMPAT and vt not in existing_user_types and len(derived) < 3:
                    enc = (
                        {"name": "category", "value": series_names[0]}
                        if vt in ("treemap", "sunburst", "funnel")
                        else {
                            "x": "category",
                            "y": series_names
                            if len(series_names) > 1
                            and vt in ("grouped_bar", "stacked_bar", "multi_line", "stacked_area")
                            else series_names[0],
                        }
                    )
                    derived.append(
                        RichVizSpec(
                            viz_id=f"rv_{slot.slot_id}_{vt}",
                            viz_type=vt,  # type: ignore[arg-type]
                            title=f"{block.title} ({vt.replace('_', ' ').title()})",
                            data=rows,
                            encoding=enc,
                            source_ids=list(block.source_ids),
                        )
                    )
        elif not existing_user_types and ontology_nodes:
            for vt in preferred:
                if vt in _ONTOLOGY_BREAKDOWN_COMPAT and len(derived) < 2:
                    bd = _build_ontology_breakdown_viz(slot.slot_id, vt, ontology_nodes, block.source_ids)
                    if bd is not None:
                        derived.append(bd)

    return derived[:4]


def hydrate_blueprint_visuals(
    report: LivingReport,
    blueprint: ReportBlueprint,
    *,
    ontology_nodes: Sequence[dict[str, Any]] = (),
    ontology_edges: Sequence[dict[str, Any]] = (),
    prune_unpinned: bool = False,
    only_slot_ids: set[str] | None = None,
    sync_locks: bool = True,
) -> tuple[LivingReport, ReportBlueprint, list[str]]:
    """Sync locks, prune unpinned auto-derived visuals (optional), and materialize grounded slot charts."""
    slots_by_id = {s.slot_id: s for s in blueprint.slots}
    slot_order = {s.slot_id: s.order for s in blueprint.slots}
    blocks: list[ReportBlock] = [b.model_copy(deep=True) for b in report.blocks]
    changed_ids: list[str] = []
    used_slot_ids: set[str] = set()

    for idx, blk in enumerate(blocks):
        sid = map_block_to_slot_id(blk, blueprint.slots)
        used_slot_ids.add(sid)
        slot = slots_by_id.get(sid)
        new_locked = bool(slot.locked) if (sync_locks and slot is not None) else blk.locked
        next_blk = blk.model_copy(update={"slot_id": sid, "locked": new_locked})

        should_hydrate = (
            slot is not None
            and not new_locked
            and (only_slot_ids is None or sid in only_slot_ids or blk.block_id in only_slot_ids)
        )
        if should_hydrate and slot is not None:
            base_viz = list(next_blk.rich_viz_specs)
            if prune_unpinned:
                allowed = set(slot.preferred_viz_types)
                auto_prefix = f"rv_{slot.slot_id}_"
                base_viz = [
                    rv
                    for rv in base_viz
                    if rv.backing_sql is not None
                    or not rv.viz_id.startswith(auto_prefix)
                    or rv.viz_type in allowed
                ]
            extra_pref = _derive_preferred_viz_for_block(
                next_blk.model_copy(update={"rich_viz_specs": base_viz}),
                slot,
                ontology_nodes=ontology_nodes,
                ontology_edges=ontology_edges,
            )
            merged_rv = _merge_rich_viz(base_viz, extra_pref)
            if merged_rv != next_blk.rich_viz_specs:
                next_payload = copy.deepcopy(next_blk.payload)
                if merged_rv:
                    next_payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in merged_rv]
                else:
                    next_payload.pop("rich_viz_specs", None)
                next_blk = next_blk.model_copy(update={"rich_viz_specs": merged_rv, "payload": next_payload})

        if (
            next_blk.locked != blk.locked
            or next_blk.slot_id != blk.slot_id
            or next_blk.rich_viz_specs != blk.rich_viz_specs
        ):
            changed_ids.append(blk.block_id)
        blocks[idx] = next_blk

    # Materialize unlocked empty slots when real ontology graph or entity-breakdown data exists.
    onto_sources = sorted({str(n.get("source_id")) for n in ontology_nodes if n.get("source_id")})[:10]
    if not onto_sources:
        onto_sources = sorted({str(e.get("source_id")) for e in ontology_edges if e.get("source_id")})[:10]

    for slot in blueprint.slots:
        if slot.locked or slot.slot_id in used_slot_ids:
            continue
        if only_slot_ids is not None and not prune_unpinned and slot.slot_id not in only_slot_ids:
            continue
        materialized_viz: list[RichVizSpec] = []
        block_kind: BlockKind | None = None
        payload: dict[str, Any] = {}

        if "network_graph" in slot.preferred_viz_types and ontology_nodes and ontology_edges:
            net_spec = _build_ontology_network_viz(
                slot.slot_id, ontology_nodes, ontology_edges, onto_sources
            )
            if net_spec is not None:
                materialized_viz.append(net_spec)
                block_kind = (
                    BlockKind.ONTOLOGY_SNAPSHOT
                    if "ontology_snapshot" in slot.allowed_block_kinds
                    else BlockKind.CHART
                )
                payload = {
                    "nodes": [
                        {
                            "label": str(n.get("label") or n.get("node_id") or ""),
                            "entity_type": str(n.get("entity_type") or "Entity"),
                        }
                        for n in ontology_nodes[:12]
                    ]
                }
        elif "chart" in slot.allowed_block_kinds and slot.preferred_viz_types and ontology_nodes:
            for vt in slot.preferred_viz_types:
                if vt in _ONTOLOGY_BREAKDOWN_COMPAT and len(materialized_viz) < 2:
                    bd = _build_ontology_breakdown_viz(slot.slot_id, vt, ontology_nodes, onto_sources)
                    if bd is not None:
                        materialized_viz.append(bd)
            if materialized_viz:
                block_kind = BlockKind.CHART

        if materialized_viz and block_kind is not None:
            payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in materialized_viz]
            blocks.append(
                ReportBlock(
                    block_id=slot.slot_id,
                    slot_id=slot.slot_id,
                    kind=block_kind,
                    title=slot.title,
                    order=slot.order,
                    locked=False,
                    payload=payload,
                    rich_viz_specs=materialized_viz,
                    source_ids=list(onto_sources),
                    updated_in_version=report.version,
                )
            )
            changed_ids.append(slot.slot_id)
            used_slot_ids.add(slot.slot_id)

    ordered = [
        b.model_copy(update={"order": i})
        for i, b in enumerate(
            sorted(blocks, key=lambda item: (slot_order.get(item.slot_id or item.block_id, 999), item.order))
        )
    ]
    next_report = report.model_copy(update={"blocks": ordered})
    next_bp = refresh_slot_summaries(blueprint, next_report)
    return next_report, next_bp, changed_ids


def _merge_rich_viz(existing: Sequence[RichVizSpec], incoming: Sequence[RichVizSpec]) -> list[RichVizSpec]:
    merged: list[RichVizSpec] = []
    seen_ids: dict[str, int] = {}
    has_kpi_grid = False
    for rv in [*existing, *incoming]:
        # Deduplicate singleton kpi_sparkline_grid so follow-ups never stack identical KPI strips.
        if rv.viz_type == "kpi_sparkline_grid":
            if has_kpi_grid:
                idx = next(i for i, x in enumerate(merged) if x.viz_type == "kpi_sparkline_grid")
                merged[idx] = rv.model_copy(deep=True)
                continue
            has_kpi_grid = True
        if rv.viz_id in seen_ids:
            merged[seen_ids[rv.viz_id]] = rv.model_copy(deep=True)
        else:
            seen_ids[rv.viz_id] = len(merged)
            merged.append(rv.model_copy(deep=True))
    return merged[:6]


def reconcile_turn_into_report(
    *,
    project_id: str,
    existing_report: LivingReport | None,
    existing_blueprint: ReportBlueprint | None,
    draft_blueprint: ReportBlueprint | None = None,
    active_pack: ResearchPack | None = None,
    max_slots: int = 10,
    run_id: str | None = None,
    query: str,
    answer: str,
    views: Sequence[ViewSpec] = (),
    sql_results: Sequence[dict[str, Any]] = (),
    doc_snippets: Sequence[dict[str, Any]] = (),
    citations: Sequence[Citation] = (),
    provenance: ExecutionProvenance | None = None,
    reconciliation: ReportReconciliationBundle | None = None,
    extra_rich_viz: Sequence[RichVizSpec] = (),
    verified_source_ids: set[str] | None = None,
    ontology_nodes: Sequence[dict[str, Any]] = (),
    ontology_edges: Sequence[dict[str, Any]] = (),
    trigger_reason: TriggerReason = "user_run",
    now: datetime | None = None,
) -> tuple[LivingReport, ReportBlueprint, ReportVersionDiff, list[str]]:
    """Reconcile a completed run into `(report, blueprint, diff, changed_block_ids)`.

    Guarantees:
    - Follow-ups merge into canonical blueprint slots (0 duplicate sections).
    - Locked slots are NEVER overwritten; instead emit `locked_suggestion` `BlockDiff` records.
    - Total blueprint slots never exceed `max_slots`.
    """
    ts = now or utcnow()
    all_rich_viz = _merge_rich_viz(
        views_to_rich_viz_specs(views, sql_results, verified_source_ids=verified_source_ids),
        [
            rv.model_copy(
                update={
                    "source_ids": [
                        s for s in rv.source_ids if verified_source_ids is None or s in verified_source_ids
                    ]
                }
            )
            for rv in extra_rich_viz
        ],
    )

    # --- Turn 1: Initialize LivingReport v1 + canonical ReportBlueprint ---
    if existing_report is None:
        report = build_initial_report(
            project_id=project_id,
            query=query,
            answer=answer,
            views=views,
            sql_results=sql_results,
            doc_snippets=doc_snippets,
            citations=citations,
            provenance=provenance,
            pack_id=active_pack.pack_id if active_pack is not None else "general",
            now=ts,
        )
        seed_blueprint = draft_blueprint if draft_blueprint is not None else existing_blueprint
        if seed_blueprint is not None:
            blueprint = seed_blueprint.model_copy(
                update={"report_id": report.report_id, "project_id": project_id, "max_slots": max_slots, "updated_at": ts}
            )
        else:
            blueprint = build_default_blueprint(
                active_pack,
                report_id=report.report_id,
                project_id=project_id,
                title=report.title,
                max_slots=max_slots,
                now=ts,
            )

        # Tag blocks with canonical slot_ids + attach rich_viz_specs + honor pre-locked slots.
        slots_by_id = {s.slot_id: s for s in blueprint.slots}
        tagged_blocks: list[ReportBlock] = []
        chart_viz = [rv for rv in all_rich_viz if rv.viz_type != "kpi_sparkline_grid"]
        kpi_viz = [rv for rv in all_rich_viz if rv.viz_type == "kpi_sparkline_grid"]
        for blk in report.blocks:
            sid = map_block_to_slot_id(blk, blueprint.slots)
            slot = slots_by_id.get(sid)
            payload = copy.deepcopy(blk.payload)
            blk_viz: list[RichVizSpec] = []
            if blk.kind == BlockKind.CHART and chart_viz:
                blk_viz = chart_viz
            elif blk.kind == BlockKind.KPI_STRIP and kpi_viz:
                blk_viz = kpi_viz
            preferred_viz = _derive_preferred_viz_for_block(
                blk, slot, ontology_nodes=ontology_nodes, ontology_edges=ontology_edges
            )
            blk_viz = _merge_rich_viz(blk_viz, preferred_viz)
            if blk_viz:
                payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in blk_viz]
            tagged_blocks.append(
                blk.model_copy(
                    update={
                        "slot_id": sid,
                        "locked": bool(slot.locked) if slot is not None else False,
                        "payload": payload,
                        "rich_viz_specs": blk_viz,
                    }
                )
            )
        report = report.model_copy(update={"blocks": tagged_blocks})
        if ontology_nodes or ontology_edges:
            report, blueprint, _mat_ids = hydrate_blueprint_visuals(
                report,
                blueprint,
                ontology_nodes=ontology_nodes,
                ontology_edges=ontology_edges,
                prune_unpinned=False,
                only_slot_ids={s.slot_id for s in blueprint.slots if s.slot_id not in {b.slot_id for b in report.blocks}},
                sync_locks=False,
            )
        blueprint = refresh_slot_summaries(
            blueprint, report, updated_slot_ids=[b.slot_id or b.block_id for b in report.blocks]
        )
        diff = compute_report_diff(
            None,
            report,
            run_id=run_id,
            trigger_reason=trigger_reason,
            slot_reasons={b.slot_id or b.block_id: "Initial Living Brief section." for b in report.blocks},
            now=ts,
        )
        return report, blueprint, diff, [b.block_id for b in report.blocks]

    # --- Turn 2+: Blueprint-governed in-place reconciliation ---
    blueprint = (
        existing_blueprint.model_copy(update={"max_slots": max_slots})
        if existing_blueprint is not None
        else infer_blueprint_from_existing_report(existing_report, active_pack, max_slots=max_slots)
    )
    if reconciliation is not None and reconciliation.evolution_patches:
        blueprint, _ = apply_blueprint_evolution(blueprint, reconciliation.evolution_patches, now=ts)

    slots_by_id = {s.slot_id: s for s in blueprint.slots}
    blocks: list[ReportBlock] = [
        b.model_copy(
            deep=True,
            update={"slot_id": b.slot_id or map_block_to_slot_id(b, blueprint.slots)},
        )
        for b in sorted(existing_report.blocks, key=lambda item: item.order)
    ]

    if reconciliation is not None and reconciliation.slot_updates:
        proposals = list(reconciliation.slot_updates)
    else:
        proposals = _route_deterministically(
            blueprint,
            query=query,
            answer=answer,
            views=views,
            rich_viz_specs=all_rich_viz,
            citations=citations,
            provenance=provenance,
            existing_blocks=blocks,
        )

    next_version = existing_report.version + 1
    changed_ids: list[str] = []
    updated_slot_ids: list[str] = []
    slot_reasons: dict[str, str] = {}
    locked_suggestions: list[BlockDiff] = []

    def find_block_for_slot(slot_id: str, kind: BlockKind) -> int | None:
        for i, blk in enumerate(blocks):
            if blk.slot_id == slot_id or blk.block_id == slot_id:
                return i
        # Singleton kind fallback prevents duplicate executive_summary / pros_cons / kpi_strip / matrix.
        if kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.KPI_STRIP, BlockKind.PROS_CONS, BlockKind.COMPARISON_MATRIX):
            for i, blk in enumerate(blocks):
                if blk.kind == kind:
                    return i
        return None

    for prop in proposals:
        slot = slots_by_id.get(prop.slot_id)
        if slot is None:
            # Never create rogue duplicate slots outside the blueprint; route to closest existing slot.
            slot = next((s for s in blueprint.slots if s.slot_id == "key_findings"), blueprint.slots[-1])
        kind = _kind_from_str(prop.block_kind)
        idx = find_block_for_slot(slot.slot_id, kind)
        target_blk = blocks[idx] if idx is not None else None
        safe_sources = [
            s for s in _dedupe(prop.source_ids) if verified_source_ids is None or s in verified_source_ids
        ]
        safe_viz = [
            rv.model_copy(
                update={
                    "source_ids": [
                        s for s in rv.source_ids if verified_source_ids is None or s in verified_source_ids
                    ]
                }
            )
            for rv in prop.rich_viz_specs
        ]
        slot_reasons[slot.slot_id] = prop.why_changed or f"Updated from '{query[:80]}'."

        # STRICT LOCKED SLOT PROTECTION — never overwrite; stage suggestion diff!
        if slot.locked or (target_blk is not None and target_blk.locked):
            proposed_payload = copy.deepcopy(prop.payload)
            if prop.markdown and target_blk is not None:
                proposed_payload["markdown"] = _merge_narrative_in_place(
                    str(target_blk.payload.get("markdown") or ""),
                    prop.markdown,
                    op=prop.op,
                    version=next_version,
                    query=query,
                )
            elif prop.markdown:
                proposed_payload["markdown"] = prop.markdown
            locked_suggestions.append(
                BlockDiff(
                    slot_id=slot.slot_id,
                    block_id=target_blk.block_id if target_blk is not None else slot.slot_id,
                    title=target_blk.title if target_blk is not None else slot.title,
                    change_type="locked_suggestion",
                    before_excerpt=_safe_excerpt(
                        str(target_blk.payload.get("markdown") or target_blk.title) if target_blk else ""
                    ),
                    after_excerpt=_safe_excerpt(prop.markdown or str(prop.payload)[:240]),
                    new_source_ids=safe_sources,
                    proposed_payload=proposed_payload,
                    proposed_rich_viz=safe_viz,
                    why_changed=prop.why_changed or f"Suggested update for locked slot '{slot.title}'.",
                    status="pending",
                )
            )
            continue

        if target_blk is None:
            payload = copy.deepcopy(prop.payload)
            if prop.markdown:
                payload["markdown"] = prop.markdown
            if safe_viz:
                payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in safe_viz]
            new_blk = ReportBlock(
                block_id=slot.slot_id,
                slot_id=slot.slot_id,
                kind=kind,
                title=prop.title or slot.title,
                order=len(blocks),
                locked=False,
                payload=payload,
                rich_viz_specs=safe_viz,
                source_ids=safe_sources,
                updated_in_version=next_version,
            )
            blocks.append(new_blk)
            changed_ids.append(new_blk.block_id)
            updated_slot_ids.append(slot.slot_id)
            continue

        assert idx is not None
        merged_payload = copy.deepcopy(target_blk.payload)
        if target_blk.kind == BlockKind.PROS_CONS or kind == BlockKind.PROS_CONS:
            incoming_pc = dict(prop.payload)
            if (
                not incoming_pc.get("pros")
                and not incoming_pc.get("cons")
                and not incoming_pc.get("strengths")
                and not incoming_pc.get("risks")
                and (prop.markdown or incoming_pc.get("markdown"))
            ):
                note_text = " ".join(str(prop.markdown or incoming_pc.get("markdown")).split())[:280]
                incoming_pc["cons"] = [{"text": note_text, "source_ids": safe_sources[:4]}]
            merged_payload = _merge_pros_cons(merged_payload, incoming_pc)
        elif target_blk.kind == BlockKind.COMPARISON_MATRIX or kind == BlockKind.COMPARISON_MATRIX:
            if prop.payload.get("entities") or prop.payload.get("groups"):
                merged_payload = _merge_comparison_matrix(merged_payload, prop.payload)
        elif target_blk.kind == BlockKind.KPI_STRIP:
            merged_payload = _merge_kpis(merged_payload, prop.payload, replace=(prop.op == "replace"))
        elif target_blk.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
            incoming_md = prop.markdown or str(prop.payload.get("markdown") or "")
            if incoming_md:
                merged_payload["markdown"] = _merge_narrative_in_place(
                    str(merged_payload.get("markdown") or ""),
                    incoming_md,
                    op=prop.op,
                    version=next_version,
                    query=query,
                )
            for k, v in prop.payload.items():
                if k != "markdown":
                    merged_payload[k] = copy.deepcopy(v)
        else:
            merged_payload = {**merged_payload, **copy.deepcopy(prop.payload)}

        merged_viz = _merge_rich_viz(target_blk.rich_viz_specs, safe_viz)
        if merged_viz:
            merged_payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in merged_viz]

        merged_sources = _dedupe([*target_blk.source_ids, *safe_sources])
        if (
            merged_payload != target_blk.payload
            or merged_viz != target_blk.rich_viz_specs
            or merged_sources != target_blk.source_ids
        ):
            blocks[idx] = target_blk.model_copy(
                update={
                    "slot_id": slot.slot_id,
                    "payload": merged_payload,
                    "rich_viz_specs": merged_viz,
                    "source_ids": merged_sources,
                    "updated_in_version": next_version,
                }
            )
            if target_blk.block_id not in changed_ids:
                changed_ids.append(target_blk.block_id)
            if slot.slot_id not in updated_slot_ids:
                updated_slot_ids.append(slot.slot_id)

    # Order blocks canonically by blueprint slot order and ensure preferred viz types stay hydrated.
    slot_order = {s.slot_id: s.order for s in blueprint.slots}
    ordered_blocks: list[ReportBlock] = []
    for i, b in enumerate(
        sorted(blocks, key=lambda b: (slot_order.get(b.slot_id or b.block_id, 999), b.order))
    ):
        slot = slots_by_id.get(b.slot_id or b.block_id)
        if slot is not None and not slot.locked and not b.locked and (b.block_id in changed_ids or slot.slot_id in updated_slot_ids):
            extra_pref = _derive_preferred_viz_for_block(
                b, slot, ontology_nodes=ontology_nodes, ontology_edges=ontology_edges
            )
            if extra_pref:
                merged_rv = _merge_rich_viz(b.rich_viz_specs, extra_pref)
                if merged_rv != b.rich_viz_specs:
                    new_payload = copy.deepcopy(b.payload)
                    new_payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in merged_rv]
                    b = b.model_copy(
                        update={
                            "rich_viz_specs": merged_rv,
                            "payload": new_payload,
                            "updated_in_version": next_version,
                        }
                    )
                    if b.block_id not in changed_ids:
                        changed_ids.append(b.block_id)
                    if slot.slot_id not in updated_slot_ids:
                        updated_slot_ids.append(slot.slot_id)
        ordered_blocks.append(b.model_copy(update={"order": i}))

    # Materialize empty ontology/breakdown slots & hydrate preferred viz on updated slots only.
    temp_report = existing_report.model_copy(
        update={"version": next_version, "blocks": ordered_blocks, "updated_at": ts}
    )
    if ontology_nodes or ontology_edges:
        existing_slot_ids = {b.slot_id or b.block_id for b in ordered_blocks}
        empty_slots = {s.slot_id for s in blueprint.slots if s.slot_id not in existing_slot_ids}
        if empty_slots:
            temp_report, blueprint, mat_ids = hydrate_blueprint_visuals(
                temp_report,
                blueprint,
                ontology_nodes=ontology_nodes,
                ontology_edges=ontology_edges,
                prune_unpinned=False,
                only_slot_ids=empty_slots,
                sync_locks=False,
            )
            for mid in mat_ids:
                if mid not in changed_ids:
                    changed_ids.append(mid)
                if mid not in updated_slot_ids:
                    updated_slot_ids.append(mid)
            ordered_blocks = list(temp_report.blocks)

    updated_report = (
        existing_report.model_copy(
            update={"version": next_version, "blocks": ordered_blocks, "updated_at": ts}
        )
        if changed_ids
        else existing_report.model_copy(deep=True)
    )
    updated_blueprint = refresh_slot_summaries(
        blueprint, updated_report, updated_slot_ids=updated_slot_ids
    )
    diff = compute_report_diff(
        existing_report,
        updated_report,
        run_id=run_id,
        trigger_reason=reconciliation.trigger_reason if reconciliation else trigger_reason,
        slot_reasons=slot_reasons,
        locked_suggestions=locked_suggestions,
        now=ts,
    )
    if not diff.id:
        diff = diff.model_copy(update={"id": new_id("dif")})
    return updated_report, updated_blueprint, diff, changed_ids
