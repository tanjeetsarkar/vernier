"""Two-stage Blueprint-aware Living Report reconciler running inside `vernier-harness`.

Pure Python + `vernier_contracts` (ZERO imports from `omni_bi`) so `Dockerfile.harness`
stays slim and isolated.
- Stage A (`BlueprintRouter`): maps findings to canonical `slot_id`s (optional fast-tier LLM
  routing with strict deterministic fallback) and enforces bounded `<= max_slots` evolution.
- Stage B (`SectionMerger`): emits `SlotUpdateProposal` payloads and `RichVizSpec` charts
  with backing SQL, `snapshot_id`, and verified `source_ids`.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Sequence
from typing import Any

from vernier_contracts.reports_v2 import (
    BlueprintEvolutionPatch,
    ReportReconciliationBundle,
    RichVizSpec,
    SectionSlot,
    SlotUpdateProposal,
    TriggerReason,
    VizType,
)
from vernier_harness.llm import HarnessLLMClient, MockHarnessLLM

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"the", "and", "for", "with", "this", "that", "from", "what", "how", "are", "was"})
_RISK_TERMS = ("risk", "concentration", "drawback", "caveat", "strength", "advantage", "warning", "pros", "cons")
_TEMPORAL_RE = re.compile(
    r"^(?:\d{4}(?:[-/](?:0[1-9]|1[0-2])(?:[-/](?:0[1-9]|[12]\d|3[01]))?)?|\d{4}\s*Q[1-4]|Q[1-4]\s*\d{4})$",
    re.IGNORECASE,
)


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 2 and t not in _STOP}


def _is_num(val: Any) -> bool:
    return isinstance(val, int | float) and not isinstance(val, bool) and math.isfinite(val)


def _extract_json_obj(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    if "```" in text:
        parts = text.split("```")
        for chunk in parts:
            cleaned = chunk.strip()
            if cleaned.startswith("json"):
                cleaned = cleaned[4:].strip()
            if cleaned.startswith("{"):
                text = cleaned
                break
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _pick_preferred_viz(
    candidates: Sequence[str], preferred: Sequence[str], fallback: VizType
) -> VizType:
    allowed = set(candidates)
    for pref in preferred:
        if pref in allowed:
            return pref  # type: ignore[return-value]
    return fallback


def _synthesize_rich_viz(
    sql_results: Sequence[dict[str, Any]],
    observed_ids: set[str],
    preferred_viz: Sequence[str] = (),
    ontology_nodes: Sequence[dict[str, Any]] = (),
    ontology_edges: Sequence[dict[str, Any]] = (),
    include_network_graph: bool = False,
) -> list[RichVizSpec]:
    """Infer rich ECharts-ready `RichVizSpec` specs from SQL rows & ontology, honoring `preferred_viz`."""
    specs: list[RichVizSpec] = []
    for entry in sql_results[-2:]:
        if not isinstance(entry, dict):
            continue
        cols = [str(c) for c in (entry.get("columns") or [])]
        rows = entry.get("rows") or []
        if not cols or not isinstance(rows, list) or not rows:
            continue
        source_ids = [str(s) for s in (entry.get("source_ids") or []) if str(s) in observed_ids]
        backing_sql = str(entry.get("sql") or "") or None
        snapshot_id = str(entry.get("snapshot_id") or "") or None
        num_cols = [
            i for i in range(len(cols)) if any(i < len(r) and _is_num(r[i]) for r in rows[:50] if isinstance(r, list))
        ]
        if not num_cols:
            continue

        non_num = [i for i in range(len(cols)) if i not in set(num_cols)]
        data_rows: list[dict[str, Any]] = []
        for r in rows[:100]:
            if not isinstance(r, list):
                continue
            data_rows.append({cols[i]: (r[i] if i < len(r) else None) for i in range(len(cols))})

        if len(rows) == 1 and 1 <= len(cols) <= 6:
            kpi_data = [
                {"label": cols[i].replace("_", " ").title(), "value": str(rows[0][i] if i < len(rows[0]) else "—"), "raw_value": rows[0][i] if i < len(rows[0]) and _is_num(rows[0][i]) else None}
                for i in range(len(cols))
            ]
            specs.append(
                RichVizSpec(
                    viz_id="rv_kpi_headline",
                    viz_type="kpi_sparkline_grid",
                    title="Key Quantitative Metrics",
                    data=kpi_data,
                    backing_sql=backing_sql,
                    snapshot_id=snapshot_id,
                    source_ids=source_ids,
                )
            )
            continue

        # Detect data shapes and honor slot `preferred_viz` whenever compatible.
        lower_cols = [c.lower() for c in cols]
        viz_type: VizType
        encoding: dict[str, Any]
        if "source" in lower_cols and "target" in lower_cols and num_cols:
            viz_type = _pick_preferred_viz(("sankey", "network_graph"), preferred_viz, "sankey")
            encoding = {
                "source": cols[lower_cols.index("source")],
                "target": cols[lower_cols.index("target")],
                "value": cols[num_cols[0]],
            }
        elif "start" in lower_cols and "end" in lower_cols and non_num:
            viz_type = "timeline_gantt"
            encoding = {
                "task": cols[non_num[0]],
                "start": cols[lower_cols.index("start")],
                "end": cols[lower_cols.index("end")],
            }
        elif "lat" in lower_cols and "lon" in lower_cols:
            viz_type = "geo_point_map"
            encoding = {
                "lat": cols[lower_cols.index("lat")],
                "lon": cols[lower_cols.index("lon")],
                "name": cols[non_num[0]] if non_num else cols[0],
                "value": cols[num_cols[0]],
            }
        elif non_num and any(_TEMPORAL_RE.match(str(r[non_num[0]] or "").strip()) for r in rows[:10] if isinstance(r, list) and non_num[0] < len(r)):
            if len(num_cols) > 1:
                viz_type = _pick_preferred_viz(
                    ("multi_line", "stacked_area", "area", "step_line", "grouped_bar", "stacked_bar", "line"),
                    preferred_viz,
                    "multi_line",
                )
                encoding = {"x": cols[non_num[0]], "y": [cols[i] for i in num_cols[:5]]}
            else:
                viz_type = _pick_preferred_viz(
                    ("line", "area", "step_line", "waterfall", "bar", "lollipop"),
                    preferred_viz,
                    "line",
                )
                encoding = {"x": cols[non_num[0]], "y": cols[num_cols[0]]}
        elif not non_num and len(num_cols) >= 2:
            if len(num_cols) >= 3:
                viz_type = _pick_preferred_viz(("bubble", "scatter", "heatmap"), preferred_viz, "bubble")
                encoding = {"x": cols[num_cols[0]], "y": cols[num_cols[1]], "size": cols[num_cols[2]]}
            else:
                viz_type = _pick_preferred_viz(("scatter", "histogram"), preferred_viz, "scatter")
                encoding = {"x": cols[num_cols[0]], "y": cols[num_cols[1]]}
        elif non_num and len(non_num) >= 2 and num_cols:
            viz_type = _pick_preferred_viz(("heatmap", "grouped_bar", "stacked_bar", "treemap"), preferred_viz, "heatmap")
            encoding = {"x": cols[non_num[0]], "y": cols[non_num[1]], "value": cols[num_cols[0]]}
        elif non_num and len(num_cols) > 1:
            viz_type = _pick_preferred_viz(
                ("grouped_bar", "stacked_bar", "bullet", "multi_line", "horizontal_bar", "bar"),
                preferred_viz,
                "grouped_bar",
            )
            encoding = {"x": cols[non_num[0]], "y": [cols[i] for i in num_cols[:5]]}
        elif non_num:
            viz_type = _pick_preferred_viz(
                ("bar", "horizontal_bar", "lollipop", "waterfall", "treemap", "sunburst", "funnel", "geo_choropleth", "histogram"),
                preferred_viz,
                "bar",
            )
            encoding = (
                {"region": cols[non_num[0]], "value": cols[num_cols[0]]}
                if viz_type == "geo_choropleth"
                else {"name": cols[non_num[0]], "value": cols[num_cols[0]]}
                if viz_type in ("treemap", "sunburst", "funnel")
                else {"x": cols[non_num[0]], "y": cols[num_cols[0]]}
            )
        else:
            viz_type = "histogram"
            encoding = {"x": cols[num_cols[0]]}

        specs.append(
            RichVizSpec(
                viz_id=f"rv_{viz_type}_{uuid.uuid4().hex[:6]}",
                viz_type=viz_type,
                title=f"{cols[num_cols[0]].replace('_', ' ').title()} Analysis",
                data=data_rows,
                encoding=encoding,
                backing_sql=backing_sql,
                snapshot_id=snapshot_id,
                source_ids=source_ids,
            )
        )

    if (include_network_graph or "network_graph" in preferred_viz) and ontology_nodes and ontology_edges:
        label_by_id = {str(n.get("node_id") or ""): str(n.get("label") or n.get("node_id") or "") for n in ontology_nodes}
        links = [
            {
                "source": label_by_id.get(str(e.get("source_node_id") or ""), str(e.get("source_node_id") or "")),
                "target": label_by_id.get(str(e.get("target_node_id") or ""), str(e.get("target_node_id") or "")),
                "relation": str(e.get("relation") or "RELATED_TO"),
            }
            for e in ontology_edges[:30]
            if e.get("source_node_id") and e.get("target_node_id")
        ]
        if links:
            specs.append(
                RichVizSpec(
                    viz_id="rv_ontology_network_graph",
                    viz_type="network_graph",
                    title="Entity Connections Graph",
                    data=links,
                    encoding={"source": "source", "target": "target"},
                    source_ids=sorted({str(e.get("source_id")) for e in ontology_edges if e.get("source_id") in observed_ids})[:10],
                )
            )
    return specs[:4]


def _score_slot(slot: SectionSlot, query_tokens: set[str], answer_tokens: set[str], kind: str) -> float:
    slot_tokens = _tokens(f"{slot.slot_id.replace('_', ' ')} {slot.title} {slot.purpose}")
    score = len(query_tokens & slot_tokens) * 3.0 + len(answer_tokens & slot_tokens) * 0.75
    if kind in slot.allowed_block_kinds:
        score += 1.5
    if kind == "pros_cons" and slot.slot_id == "strengths_and_risks":
        score += 4.0
    if kind == "chart" and "chart" in slot.allowed_block_kinds:
        score += 2.5
    return score


_VALID_BLOCK_KINDS = frozenset(
    {
        "executive_summary",
        "kpi_strip",
        "comparison_matrix",
        "chart",
        "pros_cons",
        "narrative_section",
        "ontology_snapshot",
    }
)


async def _llm_route_slot(
    llm: HarnessLLMClient,
    slots: Sequence[SectionSlot],
    prompt: str,
    answer: str,
    *,
    max_slots: int = 10,
) -> tuple[str | None, str, BlueprintEvolutionPatch | None]:
    """Optional `tier="fast"` router choosing an existing slot or bounded `add_slot`/`consolidate_slots`."""
    slot_lines = "\n".join(
        f"- {s.slot_id}: title={s.title!r}; purpose={s.purpose[:120]!r}; locked={s.locked}"
        for s in slots
    )
    sys_msg = (
        "You are BlueprintRouter. Prevent duplicate report sections.\n"
        "Rule 1 (Merge First): Route the finding into the SINGLE best existing slot_id whenever "
        "it fits that slot's purpose.\n"
        f"Rule 2 (Controlled Expansion): Currently {len(slots)}/{max_slots} slots exist. "
        "Emit evolution_patch op='add_slot' ONLY when the finding introduces a genuinely orthogonal "
        "dimension uncovered by every existing slot AND slot count < max_slots. "
        "If at max_slots, merge into the closest slot or emit op='consolidate_slots' (never remove locked slots).\n"
        "Reply strictly with JSON: "
        '{"slot_id": "<existing_or_new_slot_id>", "reason": "<short reason>", '
        '"evolution_patch": null | {"op": "add_slot", "slot": {"slot_id": "...", "title": "...", "purpose": "...", "allowed_block_kinds": ["narrative_section", "chart"]}, "reason": "..."}}.'
    )
    user_msg = (
        f"SLOTS:\n{slot_lines}\n\n"
        f"QUESTION: {prompt[:400]}\n\n"
        f"ANSWER EXCERPT: {answer[:800]}"
    )
    try:
        resp = await llm.chat(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
            [],
            tier="fast",
            temperature=0.0,
            timeout_seconds=20.0,
        )
    except Exception:
        return None, "", None
    parsed = _extract_json_obj(resp.content or "")
    if not parsed:
        return None, "", None
    reason = str(parsed.get("reason") or "")[:300]
    valid_ids = {s.slot_id for s in slots}
    locked_ids = {s.slot_id for s in slots if s.locked}
    raw_evo = parsed.get("evolution_patch")
    if isinstance(raw_evo, dict):
        op = str(raw_evo.get("op") or "").strip()
        evo_reason = str(raw_evo.get("reason") or reason or "Orthogonal finding.")[:400]
        if op == "add_slot" and len(slots) < max_slots and isinstance(raw_evo.get("slot"), dict):
            s_raw = raw_evo["slot"]
            raw_slug = str(s_raw.get("slot_id") or "").strip().lower()
            slug = re.sub(r"[^a-z0-9_-]+", "_", raw_slug).strip("_-")[:60]
            if slug and slug[0].isalnum() and slug not in valid_ids:
                kinds = [
                    str(k)
                    for k in (s_raw.get("allowed_block_kinds") or ["narrative_section", "chart"])
                    if str(k) in _VALID_BLOCK_KINDS
                ] or ["narrative_section"]
                try:
                    new_slot = SectionSlot(
                        slot_id=slug,
                        title=str(s_raw.get("title") or slug.replace("_", " ").title())[:120],
                        purpose=str(s_raw.get("purpose") or evo_reason)[:500],
                        order=len(slots),
                        allowed_block_kinds=kinds,
                    )
                    evo = BlueprintEvolutionPatch(op="add_slot", slot=new_slot, reason=evo_reason)
                    return new_slot.slot_id, evo_reason, evo
                except Exception:
                    pass
        elif op == "consolidate_slots":
            tgt = str(raw_evo.get("target_slot_id") or "").strip()
            srcs = [
                str(x).strip()
                for x in (raw_evo.get("source_slot_ids") or [])
                if str(x).strip() in valid_ids
                and str(x).strip() != tgt
                and str(x).strip() not in locked_ids
            ]
            if tgt in valid_ids and srcs:
                evo = BlueprintEvolutionPatch(
                    op="consolidate_slots",
                    target_slot_id=tgt,
                    source_slot_ids=srcs,
                    reason=evo_reason,
                )
                return tgt, evo_reason, evo

    raw_sid = str(parsed.get("slot_id") or "").strip()
    if raw_sid in valid_ids:
        return raw_sid, reason, None
    return None, "", None


async def reconcile_for_commit(
    *,
    blueprint: dict[str, Any] | None,
    prompt: str,
    answer: str,
    sql_results: Sequence[dict[str, Any]],
    observed_ids: set[str],
    ontology_nodes: Sequence[dict[str, Any]] = (),
    ontology_edges: Sequence[dict[str, Any]] = (),
    llm: HarnessLLMClient | None = None,
    trigger_reason: TriggerReason = "user_run",
) -> ReportReconciliationBundle | None:
    """Run Stage A (`BlueprintRouter`) + Stage B (`SectionMerger`) before `commit_run`."""
    if not blueprint or not isinstance(blueprint.get("slots"), list) or not blueprint["slots"]:
        # Still emit rich_viz specs on Turn 1 when no blueprint exists in Postgres yet.
        rich_viz = _synthesize_rich_viz(sql_results, observed_ids)
        return (
            ReportReconciliationBundle(slot_updates=[], evolution_patches=[], trigger_reason=trigger_reason)
            if not rich_viz
            else ReportReconciliationBundle(
                slot_updates=[
                    SlotUpdateProposal(
                        slot_id="visual_analysis",
                        op="merge_into_slot",
                        block_kind="chart",
                        rich_viz_specs=[rv for rv in rich_viz if rv.viz_type != "kpi_sparkline_grid"],
                        source_ids=sorted(observed_ids)[:12],
                        why_changed="Synthesized initial visualizations from SQL evidence.",
                    )
                ],
                trigger_reason=trigger_reason,
            )
        )

    slots: list[SectionSlot] = []
    for raw in blueprint["slots"]:
        try:
            slots.append(SectionSlot.model_validate(raw))
        except Exception:
            continue
    if not slots:
        return None

    chart_preferred = [
        vt
        for s in slots
        if s.allowed_block_kinds and s.allowed_block_kinds[0] == "chart"
        for vt in s.preferred_viz_types
    ]
    wants_network = any("network_graph" in s.preferred_viz_types for s in slots)
    rich_viz = _synthesize_rich_viz(
        sql_results,
        observed_ids,
        chart_preferred,
        ontology_nodes=ontology_nodes,
        ontology_edges=ontology_edges,
        include_network_graph=wants_network,
    )
    q_tokens = _tokens(prompt)
    a_tokens = _tokens(answer)
    sources = sorted(observed_ids)[:20]

    proposals: list[SlotUpdateProposal] = []
    evolution: list[BlueprintEvolutionPatch] = []

    # Route `network_graph` specs into the slot requesting them, and other charts into the chart slot.
    net_viz = [rv for rv in rich_viz if rv.viz_type == "network_graph"]
    if net_viz:
        net_slot = next((s for s in slots if "network_graph" in s.preferred_viz_types), None)
        if net_slot is not None:
            proposals.append(
                SlotUpdateProposal(
                    slot_id=net_slot.slot_id,
                    op="merge_into_slot" if net_slot.merge_policy == "merge_in_place" else net_slot.merge_policy,
                    block_kind="comparison_matrix" if "comparison_matrix" in net_slot.allowed_block_kinds else "chart",
                    rich_viz_specs=net_viz,
                    source_ids=sources,
                    why_changed=f"Attached entity connection graph for '{prompt[:80]}'.",
                )
            )
    chart_viz = [rv for rv in rich_viz if rv.viz_type not in ("kpi_sparkline_grid", "network_graph")]
    if chart_viz:
        chart_slot = max(slots, key=lambda s: _score_slot(s, q_tokens, set(), "chart"))
        proposals.append(
            SlotUpdateProposal(
                slot_id=chart_slot.slot_id,
                op="merge_into_slot" if chart_slot.merge_policy == "merge_in_place" else chart_slot.merge_policy,
                block_kind="chart",
                rich_viz_specs=chart_viz,
                source_ids=sources,
                why_changed=f"Attached {len(chart_viz)} visualization(s) for '{prompt[:80]}'.",
            )
        )

    # Narrative routing: optional fast-tier LLM router -> deterministic fallback.
    routed_slot_id: str | None = None
    routed_reason = ""
    effective_slots = list(slots)
    max_slots = int(blueprint.get("max_slots") or 10)
    if llm is not None and not isinstance(llm, MockHarnessLLM):
        routed_slot_id, routed_reason, evo = await _llm_route_slot(
            llm, slots, prompt, answer, max_slots=max_slots
        )
        if evo is not None:
            evolution.append(evo)
            if evo.op == "add_slot" and evo.slot is not None:
                effective_slots.append(evo.slot)

    if routed_slot_id is None:
        lower_combo = f"{prompt} {answer}".lower()
        if any(t in lower_combo for t in _RISK_TERMS):
            risk_slot = next((s for s in effective_slots if "pros_cons" in s.allowed_block_kinds or s.slot_id == "strengths_and_risks"), None)
            if risk_slot is not None:
                routed_slot_id = risk_slot.slot_id
                routed_reason = f"Matched risk/strength framing in '{prompt[:80]}'."
        if routed_slot_id is None:
            pool = [s for s in effective_slots if "narrative_section" in s.allowed_block_kinds and s.slot_id != "exec_summary"] or effective_slots
            best = max(pool, key=lambda s: _score_slot(s, q_tokens, a_tokens, "narrative_section"))
            routed_slot_id = best.slot_id
            routed_reason = f"Merged follow-up into canonical slot '{best.title}'."

    target_slot = next((s for s in effective_slots if s.slot_id == routed_slot_id), effective_slots[0])
    target_kind = "pros_cons" if "pros_cons" in target_slot.allowed_block_kinds and any(t in f"{prompt} {answer}".lower() for t in _RISK_TERMS) else "narrative_section"
    payload: dict[str, Any] = {}
    if target_kind == "pros_cons":
        # Lightweight line extraction matching Core's pros/cons shape (zero omni_bi import).
        cons: list[dict[str, Any]] = []
        pros: list[dict[str, Any]] = []
        for line in answer.splitlines():
            stripped = line.strip().lstrip("-*• ").strip()
            if not stripped:
                continue
            low = stripped.lower()
            if any(w in low for w in ("risk", "concentration", "drawback", "caveat", "warning", "drop")):
                cons.append({"text": stripped[:280], "source_ids": sources[:4]})
            elif any(w in low for w in ("strength", "advantage", "upside", "benefit", "strong")):
                pros.append({"text": stripped[:280], "source_ids": sources[:4]})
        if not cons and not pros:
            cons.append({"text": " ".join(answer.split())[:280], "source_ids": sources[:4]})
        payload = {"pros": pros[:6], "cons": cons[:6]}

    proposals.append(
        SlotUpdateProposal(
            slot_id=target_slot.slot_id,
            op=target_slot.merge_policy if target_slot.merge_policy != "merge_in_place" else "merge_into_slot",
            block_kind=target_kind,
            title=target_slot.title,
            markdown=answer.strip() if target_kind != "pros_cons" else None,
            payload=payload,
            source_ids=sources,
            why_changed=routed_reason or f"Updated '{target_slot.title}' from latest run.",
        )
    )
    return ReportReconciliationBundle(
        slot_updates=proposals,
        evolution_patches=evolution,
        trigger_reason=trigger_reason,
    )
