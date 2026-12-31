"""Canonical `ReportBlueprint` defaults, backfill inference, evolution rules, and slot summaries."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.models import utcnow
from omni_bi.plugins.packs import ResearchPack
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from vernier_contracts.reports_v2 import (
    BlueprintEvolutionPatch,
    ReportBlueprint,
    SectionSlot,
)


def slugify_slot_id(raw: str, fallback: str = "section") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")[:60]
    if not slug or not slug[0].isalnum():
        return fallback
    return slug


def _slot(
    slot_id: str,
    title: str,
    purpose: str,
    order: int,
    *,
    allowed_block_kinds: Sequence[str] = ("narrative_section", "chart"),
    preferred_viz_types: Sequence[str] = (),
    merge_policy: str = "merge_in_place",
) -> SectionSlot:
    return SectionSlot(
        slot_id=slot_id,
        title=title,
        purpose=purpose,
        order=order,
        allowed_block_kinds=list(allowed_block_kinds),
        preferred_viz_types=list(preferred_viz_types),  # type: ignore[arg-type]
        merge_policy=merge_policy,  # type: ignore[arg-type]
    )


DEFAULT_PACK_BLUEPRINTS: dict[str, tuple[SectionSlot, ...]] = {
    "general": (
        _slot(
            "exec_summary",
            "Executive Summary",
            "Top-line synthesis, headline answer, and key takeaways across all sources.",
            0,
            allowed_block_kinds=("executive_summary", "narrative_section"),
            merge_policy="merge_in_place",
        ),
        _slot(
            "key_metrics",
            "Key Metrics",
            "Headline KPIs, quantitative counts, period deltas, and summary figures.",
            1,
            allowed_block_kinds=("kpi_strip",),
            preferred_viz_types=("kpi_sparkline_grid",),
            merge_policy="replace",
        ),
        _slot(
            "visual_analysis",
            "Trends & Visual Analysis",
            "Primary charts, trends, distributions, rankings, and quantitative breakdowns.",
            2,
            allowed_block_kinds=("chart", "narrative_section"),
            preferred_viz_types=("bar", "line", "scatter", "waterfall"),
            merge_policy="merge_in_place",
        ),
        _slot(
            "comparison_and_entities",
            "Comparison & Entity Matrix",
            "Side-by-side comparison tables, entity profiles, relationships, and networks.",
            3,
            allowed_block_kinds=("comparison_matrix", "ontology_snapshot", "chart"),
            preferred_viz_types=("comparison_matrix", "network_graph"),
            merge_policy="merge_in_place",
        ),
        _slot(
            "strengths_and_risks",
            "Strengths & Risks",
            "Pros, cons, risks, supplier/vendor concentration, caveats, vulnerabilities, and trade-offs.",
            4,
            allowed_block_kinds=("pros_cons", "narrative_section"),
            merge_policy="merge_in_place",
        ),
        _slot(
            "key_findings",
            "Key Findings & Analysis",
            "Detailed evidence-backed findings, deep-dive narrative, and follow-up conclusions.",
            5,
            allowed_block_kinds=("narrative_section", "chart"),
            merge_policy="merge_in_place",
        ),
    ),
    "finance_market": (
        _slot(
            "exec_summary",
            "Executive Thesis",
            "Core investment or market thesis, top-line conclusion, and headline takeaways.",
            0,
            allowed_block_kinds=("executive_summary",),
        ),
        _slot(
            "key_metrics",
            "Key Financial Metrics",
            "Revenue, margin, growth, valuation multiples, and period-over-period KPIs.",
            1,
            allowed_block_kinds=("kpi_strip",),
            preferred_viz_types=("kpi_sparkline_grid",),
            merge_policy="replace",
        ),
        _slot(
            "financial_trends",
            "Financial Trends & Variance",
            "Time-series performance, revenue/cost bridges, waterfall variances, and segments.",
            2,
            allowed_block_kinds=("chart", "narrative_section"),
            preferred_viz_types=("multi_line", "waterfall", "stacked_bar"),
        ),
        _slot(
            "competitive_landscape",
            "Competitors & Market Share",
            "Peer benchmarking, market positioning, pricing tiers, and comparison matrices.",
            3,
            allowed_block_kinds=("comparison_matrix", "chart"),
            preferred_viz_types=("comparison_matrix", "bubble", "grouped_bar"),
        ),
        _slot(
            "strengths_and_risks",
            "Catalysts & Risk Factors",
            "Upside catalysts, downside risks, concentration, regulatory exposure, and caveats.",
            4,
            allowed_block_kinds=("pros_cons", "narrative_section"),
        ),
        _slot(
            "key_findings",
            "Detailed Findings & Lineage",
            "Cross-source filings synthesis, methodology notes, and open verification gaps.",
            5,
            allowed_block_kinds=("narrative_section",),
            merge_policy="append_subpoint",
        ),
    ),
    "software_tech": (
        _slot(
            "exec_summary",
            "Executive Summary",
            "Product overview, positioning summary, and primary recommendation.",
            0,
            allowed_block_kinds=("executive_summary",),
        ),
        _slot(
            "key_metrics",
            "Key Benchmarks & Pricing KPIs",
            "Headline latency, throughput, pricing, rating, and adoption figures.",
            1,
            allowed_block_kinds=("kpi_strip",),
            preferred_viz_types=("kpi_sparkline_grid",),
            merge_policy="replace",
        ),
        _slot(
            "architecture_and_benchmarks",
            "Benchmarks & Performance",
            "Performance charts, scaling curves, cost-per-unit comparisons, and latency distributions.",
            2,
            allowed_block_kinds=("chart", "narrative_section"),
            preferred_viz_types=("grouped_bar", "scatter", "boxplot", "line"),
        ),
        _slot(
            "feature_matrix",
            "Feature & Pricing Matrix",
            "Side-by-side capability, pricing tier, SSO/AI add-on, and integration matrix.",
            3,
            allowed_block_kinds=("comparison_matrix",),
            preferred_viz_types=("comparison_matrix",),
        ),
        _slot(
            "strengths_and_risks",
            "Strengths, Trade-offs & Risks",
            "Developer pros, lock-in risks, reliability caveats, and migration trade-offs.",
            4,
            allowed_block_kinds=("pros_cons", "narrative_section"),
        ),
        _slot(
            "key_findings",
            "Ecosystem & Adoption Notes",
            "Community sentiment, integration details, and implementation considerations.",
            5,
            allowed_block_kinds=("narrative_section",),
        ),
    ),
    "pharma_medicine": (
        _slot(
            "exec_summary",
            "Clinical Executive Summary",
            "Indication summary, efficacy headline, and key clinical takeaway.",
            0,
            allowed_block_kinds=("executive_summary",),
        ),
        _slot(
            "key_metrics",
            "Key Clinical Endpoints",
            "Primary efficacy, response rates, NNT/NNH, dosage, and trial counts.",
            1,
            allowed_block_kinds=("kpi_strip",),
            preferred_viz_types=("kpi_sparkline_grid",),
            merge_policy="replace",
        ),
        _slot(
            "clinical_efficacy",
            "Efficacy & Trial Trends",
            "Trial outcomes, dose-response curves, comparative endpoint charts, and cohorts.",
            2,
            allowed_block_kinds=("chart", "narrative_section"),
            preferred_viz_types=("grouped_bar", "line", "boxplot"),
        ),
        _slot(
            "competing_therapies",
            "Competing Therapies & Generics",
            "Standard-of-care comparisons, alternatives, formulations, and active ingredients.",
            3,
            allowed_block_kinds=("comparison_matrix", "ontology_snapshot"),
            preferred_viz_types=("comparison_matrix", "network_graph"),
        ),
        _slot(
            "strengths_and_risks",
            "Safety, Adverse Events & Pros/Cons",
            "Contraindications, side effects, boxed warnings, interactions, and benefits.",
            4,
            allowed_block_kinds=("pros_cons", "narrative_section"),
        ),
        _slot(
            "key_findings",
            "Regulatory & Evidence Notes",
            "FDA/EMA labels, study limitations, and patient/clinician sentiment.",
            5,
            allowed_block_kinds=("narrative_section",),
            merge_policy="append_subpoint",
        ),
    ),
}


def build_default_blueprint(
    pack: ResearchPack | None,
    *,
    report_id: str,
    project_id: str,
    title: str = "Living Brief",
    max_slots: int = 10,
    now: datetime | None = None,
) -> ReportBlueprint:
    """Create a canonical `ReportBlueprint` initialized from `pack` (capped to `max_slots`)."""
    pack_id = pack.pack_id if pack is not None else "general"
    if pack is not None and pack.blueprint_slots:
        slots = [s.model_copy(deep=True) for s in pack.blueprint_slots[:max_slots]]
    else:
        template = DEFAULT_PACK_BLUEPRINTS.get(pack_id)
        if template is not None:
            slots = [s.model_copy(deep=True) for s in template[:max_slots]]
        elif pack is not None and pack.default_facets:
            slots = [
                _slot(
                    "exec_summary",
                    "Executive Summary",
                    "Top-line synthesis and headline findings across all sources.",
                    0,
                    allowed_block_kinds=("executive_summary",),
                ),
                _slot(
                    "key_metrics",
                    "Key Metrics",
                    "Headline quantitative metrics and period-over-period deltas.",
                    1,
                    allowed_block_kinds=("kpi_strip",),
                    preferred_viz_types=("kpi_sparkline_grid",),
                    merge_policy="replace",
                ),
            ]
            seen = {s.slot_id for s in slots}
            for facet in pack.default_facets:
                if len(slots) >= max_slots:
                    break
                sid = slugify_slot_id(facet, f"slot_{len(slots) + 1}")
                if sid in seen:
                    sid = f"{sid}_{len(slots) + 1}"
                seen.add(sid)
                slots.append(
                    _slot(
                        sid,
                        facet[:120],
                        f"Findings, metrics, and evidence covering {facet}.",
                        len(slots),
                        allowed_block_kinds=("narrative_section", "chart", "comparison_matrix"),
                    )
                )
        else:
            slots = [s.model_copy(deep=True) for s in DEFAULT_PACK_BLUEPRINTS["general"][:max_slots]]

    reindexed = [s.model_copy(update={"order": idx}) for idx, s in enumerate(slots)]
    return ReportBlueprint(
        report_id=report_id,
        project_id=project_id,
        title=title,
        pack_id=pack_id,
        version=1,
        max_slots=max_slots,
        slots=reindexed,
        evolution_log=[],
        updated_at=now or utcnow(),
    )


def map_block_to_slot_id(block: ReportBlock, slots: Sequence[SectionSlot]) -> str:
    """Resolve the canonical `slot_id` owning `block` (explicit first, then kind/id match)."""
    valid_ids = {s.slot_id for s in slots}
    if block.slot_id and block.slot_id in valid_ids:
        return block.slot_id
    if block.block_id in valid_ids:
        return block.block_id
    kind_str = str(block.kind)
    if kind_str == BlockKind.EXECUTIVE_SUMMARY.value:
        for s in slots:
            if "executive_summary" in s.allowed_block_kinds or s.slot_id == "exec_summary":
                return s.slot_id
    if kind_str == BlockKind.KPI_STRIP.value:
        for s in slots:
            if "kpi_strip" in s.allowed_block_kinds or s.slot_id == "key_metrics":
                return s.slot_id
    if kind_str == BlockKind.PROS_CONS.value:
        for s in slots:
            if "pros_cons" in s.allowed_block_kinds or s.slot_id == "strengths_and_risks":
                return s.slot_id
    if kind_str == BlockKind.COMPARISON_MATRIX.value:
        for s in slots:
            if "comparison_matrix" in s.allowed_block_kinds:
                return s.slot_id
    if kind_str == BlockKind.CHART.value:
        for s in slots:
            if "chart" in s.allowed_block_kinds:
                return s.slot_id
    for s in slots:
        if kind_str in s.allowed_block_kinds:
            return s.slot_id
    return slots[0].slot_id if slots else block.block_id


def infer_blueprint_from_existing_report(
    report: LivingReport,
    pack: ResearchPack | None = None,
    *,
    max_slots: int = 10,
) -> ReportBlueprint:
    """Backfill a `ReportBlueprint` seamlessly for legacy pre-v2.1 `living_reports` rows."""
    bp = build_default_blueprint(
        pack,
        report_id=report.report_id,
        project_id=report.project_id,
        title=report.title,
        max_slots=max_slots,
        now=report.updated_at,
    )
    slots = list(bp.slots)
    slot_ids = {s.slot_id for s in slots}
    for block in sorted(report.blocks, key=lambda b: b.order):
        if block.slot_id and block.slot_id not in slot_ids and len(slots) < max_slots:
            slots.append(
                _slot(
                    slugify_slot_id(block.slot_id),
                    block.title[:120],
                    f"Content belonging to {block.title}.",
                    len(slots),
                    allowed_block_kinds=(str(block.kind), "narrative_section"),
                )
            )
            slot_ids.add(slots[-1].slot_id)
    bp = bp.model_copy(update={"slots": [s.model_copy(update={"order": i}) for i, s in enumerate(slots)]})
    return refresh_slot_summaries(bp, report)


def _block_excerpt(block: ReportBlock, max_chars: int = 240) -> str:
    p = block.payload
    if block.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        raw = str(p.get("markdown") or p.get("summary") or p.get("text") or "").strip()
        flat = " ".join(raw.split())
        return flat[:max_chars]
    if block.kind == BlockKind.KPI_STRIP:
        items = [i for i in (p.get("items") or []) if isinstance(i, dict)]
        parts = [f"{i.get('label', '')}: {i.get('value', '')}" for i in items[:4]]
        return "; ".join(parts)[:max_chars]
    if block.kind == BlockKind.PROS_CONS:
        pros = p.get("pros") or p.get("strengths") or []
        cons = p.get("cons") or p.get("risks") or []
        return f"{len(pros)} strength(s), {len(cons)} risk(s)."[:max_chars]
    if block.kind == BlockKind.COMPARISON_MATRIX:
        entities = [str(e) for e in (p.get("entities") or [])]
        return f"Compares {', '.join(entities[:5])}."[:max_chars]
    if block.kind == BlockKind.CHART:
        if block.rich_viz_specs:
            names = ", ".join(v.viz_type for v in block.rich_viz_specs[:3])
            return f"Charts: {names} ({block.title})."[:max_chars]
        return f"Chart: {block.title}."[:max_chars]
    return block.title[:max_chars]


def refresh_slot_summaries(
    blueprint: ReportBlueprint,
    report: LivingReport,
    *,
    updated_slot_ids: Sequence[str] = (),
) -> ReportBlueprint:
    """Recompute concise Layer-2 slot summaries, statuses, and versions from `report`."""
    updated_set = set(updated_slot_ids)
    by_slot: dict[str, list[ReportBlock]] = {}
    for block in sorted(report.blocks, key=lambda b: b.order):
        sid = map_block_to_slot_id(block, blueprint.slots)
        by_slot.setdefault(sid, []).append(block)

    new_slots: list[SectionSlot] = []
    for idx, slot in enumerate(sorted(blueprint.slots, key=lambda s: s.order)):
        blocks = by_slot.get(slot.slot_id, [])
        if not blocks:
            new_slots.append(slot.model_copy(update={"order": idx, "status": "empty", "summary": ""}))
            continue
        snippets = [_block_excerpt(b, 140) for b in blocks[:2] if _block_excerpt(b, 140)]
        summary = " | ".join(snippets)[:380]
        max_ver = max(b.updated_in_version for b in blocks)
        status = "updated" if (slot.slot_id in updated_set or max_ver > 1) else "populated"
        locked = slot.locked or any(b.locked for b in blocks)
        new_slots.append(
            slot.model_copy(
                update={
                    "order": idx,
                    "status": status,
                    "summary": summary,
                    "updated_in_version": max_ver,
                    "locked": locked,
                }
            )
        )
    return blueprint.model_copy(update={"slots": new_slots, "updated_at": report.updated_at})


def apply_blueprint_evolution(
    blueprint: ReportBlueprint,
    patches: Sequence[BlueprintEvolutionPatch],
    *,
    now: datetime | None = None,
) -> tuple[ReportBlueprint, list[dict[str, Any]]]:
    """Apply bounded `BlueprintEvolutionPatch` operations respecting `max_slots`."""
    if not patches:
        return blueprint, []

    slots = [s.model_copy(deep=True) for s in sorted(blueprint.slots, key=lambda s: s.order)]
    log_entries: list[dict[str, Any]] = []
    ts = (now or utcnow()).isoformat()

    for patch in patches:
        if patch.op == "add_slot" and patch.slot is not None:
            if any(s.slot_id == patch.slot.slot_id for s in slots):
                continue
            if len(slots) >= blueprint.max_slots:
                log_entries.append(
                    {"op": "add_slot", "rejected": True, "reason": f"max_slots ({blueprint.max_slots}) reached", "slot_id": patch.slot.slot_id, "at": ts}
                )
                continue
            slots.append(patch.slot.model_copy(update={"order": len(slots)}))
            log_entries.append({"op": "add_slot", "slot_id": patch.slot.slot_id, "reason": patch.reason, "at": ts})

        elif patch.op == "rename_slot" and patch.target_slot_id and patch.new_title:
            for i, s in enumerate(slots):
                if s.slot_id == patch.target_slot_id and not s.locked:
                    slots[i] = s.model_copy(update={"title": patch.new_title[:120]})
                    log_entries.append({"op": "rename_slot", "slot_id": s.slot_id, "new_title": patch.new_title[:120], "reason": patch.reason, "at": ts})
                    break

        elif patch.op == "reorder_slots" and patch.order_ids:
            by_id = {s.slot_id: s for s in slots}
            reordered = [by_id.pop(sid) for sid in patch.order_ids if sid in by_id]
            reordered.extend(by_id.values())
            slots = [s.model_copy(update={"order": i}) for i, s in enumerate(reordered)]
            log_entries.append({"op": "reorder_slots", "order_ids": [s.slot_id for s in slots], "reason": patch.reason, "at": ts})

        elif patch.op == "consolidate_slots" and patch.target_slot_id and patch.source_slot_ids:
            keep = [s for s in slots if s.slot_id not in set(patch.source_slot_ids) or s.slot_id == patch.target_slot_id or s.locked]
            if len(keep) < len(slots):
                slots = [s.model_copy(update={"order": i}) for i, s in enumerate(keep)]
                log_entries.append({"op": "consolidate_slots", "target": patch.target_slot_id, "removed": patch.source_slot_ids, "reason": patch.reason, "at": ts})

    applied_count = sum(1 for e in log_entries if not e.get("rejected"))
    if not log_entries:
        return blueprint, []

    updated = blueprint.model_copy(
        update={
            "version": blueprint.version + (1 if applied_count else 0),
            "slots": [s.model_copy(update={"order": i}) for i, s in enumerate(slots)],
            "evolution_log": [*blueprint.evolution_log, *log_entries][-100:],
            "updated_at": now or utcnow(),
        }
    )
    return updated, log_entries
