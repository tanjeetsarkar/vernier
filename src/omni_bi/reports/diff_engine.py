"""Structured 'What Changed & Why' version diff engine and locked-suggestion applier."""

from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.models import new_id, utcnow
from omni_bi.reports.models import BlockKind, LivingReport, ReportBlock
from vernier_contracts.reports_v2 import BlockDiff, ReportVersionDiff, TriggerReason

_NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _parse_numeric(value: Any) -> float | None:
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


def _excerpt(block: ReportBlock, max_chars: int = 260) -> str:
    p = block.payload
    if block.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        raw = str(p.get("markdown") or p.get("summary") or p.get("text") or "").strip()
        return raw[:max_chars]
    if block.kind == BlockKind.KPI_STRIP:
        items = [i for i in (p.get("items") or []) if isinstance(i, dict)]
        return "; ".join(f"{i.get('label', '')}: {i.get('value', '')}" for i in items[:6])[:max_chars]
    if block.kind == BlockKind.PROS_CONS:
        pros = [str(x.get("text") if isinstance(x, dict) else x) for x in (p.get("pros") or [])]
        cons = [str(x.get("text") if isinstance(x, dict) else x) for x in (p.get("cons") or [])]
        return f"Strengths ({len(pros)}): {'; '.join(pros[:2])} | Risks ({len(cons)}): {'; '.join(cons[:2])}"[:max_chars]
    if block.kind == BlockKind.COMPARISON_MATRIX:
        entities = [str(e) for e in (p.get("entities") or [])]
        groups = [g for g in (p.get("groups") or []) if isinstance(g, dict)]
        row_count = sum(len(g.get("rows") or []) for g in groups)
        return f"Entities: {', '.join(entities[:6])} ({row_count} rows)"[:max_chars]
    if block.kind == BlockKind.CHART:
        if block.rich_viz_specs:
            return f"{len(block.rich_viz_specs)} chart(s): {', '.join(v.title for v in block.rich_viz_specs[:3])}"[:max_chars]
        return f"Chart: {block.title}"[:max_chars]
    return block.title[:max_chars]


def _compute_kpi_deltas(before: ReportBlock | None, after: ReportBlock) -> list[dict[str, Any]]:
    if after.kind != BlockKind.KPI_STRIP:
        return []
    old_items: dict[str, dict[str, Any]] = {}
    if before is not None and before.kind == BlockKind.KPI_STRIP:
        for item in before.payload.get("items") or []:
            if isinstance(item, dict) and item.get("label"):
                old_items[str(item["label"]).strip().lower()] = item
    deltas: list[dict[str, Any]] = []
    for item in after.payload.get("items") or []:
        if not isinstance(item, dict) or not item.get("label"):
            continue
        label = str(item["label"]).strip()
        prev = old_items.get(label.lower())
        if prev is None:
            continue
        old_val = prev.get("value")
        new_val = item.get("value")
        if str(old_val) == str(new_val):
            continue
        old_num = _parse_numeric(prev.get("raw_value") if prev.get("raw_value") is not None else old_val)
        new_num = _parse_numeric(item.get("raw_value") if item.get("raw_value") is not None else new_val)
        delta_pct: float | None = None
        if old_num is not None and new_num is not None and old_num != 0:
            delta_pct = round(((new_num - old_num) / abs(old_num)) * 100.0, 2)
        deltas.append(
            {
                "label": label,
                "before": old_val,
                "after": new_val,
                "delta_pct": delta_pct,
            }
        )
    return deltas


def compute_report_diff(
    before: LivingReport | None,
    after: LivingReport,
    *,
    run_id: str | None = None,
    trigger_reason: TriggerReason = "user_run",
    slot_reasons: dict[str, str] | None = None,
    locked_suggestions: Sequence[BlockDiff] = (),
    now: datetime | None = None,
) -> ReportVersionDiff:
    """Compute a structured `ReportVersionDiff` comparing `before` and `after`."""
    reasons = slot_reasons or {}
    before_by_id = {b.block_id: b for b in before.blocks} if before is not None else {}
    after_by_id = {b.block_id: b for b in after.blocks}
    block_diffs: list[BlockDiff] = []

    for bid, after_blk in after_by_id.items():
        slot_id = after_blk.slot_id or bid
        prev_blk = before_by_id.get(bid)
        if prev_blk is None:
            block_diffs.append(
                BlockDiff(
                    slot_id=slot_id,
                    block_id=bid,
                    title=after_blk.title,
                    change_type="added",
                    before_excerpt=None,
                    after_excerpt=_excerpt(after_blk),
                    kpi_deltas=[],
                    new_source_ids=list(dict.fromkeys(after_blk.source_ids)),
                    why_changed=reasons.get(slot_id) or reasons.get(bid) or "Added section from latest run.",
                    status="applied",
                )
            )
            continue

        payload_changed = prev_blk.payload != after_blk.payload
        viz_changed = prev_blk.rich_viz_specs != after_blk.rich_viz_specs
        title_changed = prev_blk.title != after_blk.title
        new_sources = [s for s in dict.fromkeys(after_blk.source_ids) if s not in set(prev_blk.source_ids)]
        if payload_changed or viz_changed or title_changed or new_sources:
            block_diffs.append(
                BlockDiff(
                    slot_id=slot_id,
                    block_id=bid,
                    title=after_blk.title,
                    change_type="updated",
                    before_excerpt=_excerpt(prev_blk),
                    after_excerpt=_excerpt(after_blk),
                    kpi_deltas=_compute_kpi_deltas(prev_blk, after_blk),
                    new_source_ids=new_sources,
                    why_changed=reasons.get(slot_id) or reasons.get(bid) or "Merged new evidence in place.",
                    status="applied",
                )
            )

    for bid, prev_blk in before_by_id.items():
        if bid not in after_by_id:
            slot_id = prev_blk.slot_id or bid
            block_diffs.append(
                BlockDiff(
                    slot_id=slot_id,
                    block_id=bid,
                    title=prev_blk.title,
                    change_type="removed",
                    before_excerpt=_excerpt(prev_blk),
                    after_excerpt=None,
                    kpi_deltas=[],
                    new_source_ids=[],
                    why_changed=reasons.get(slot_id) or reasons.get(bid) or "Section removed.",
                    status="applied",
                )
            )

    block_diffs.extend(locked_suggestions)

    counts = {
        "added": sum(1 for d in block_diffs if d.change_type == "added"),
        "updated": sum(1 for d in block_diffs if d.change_type == "updated"),
        "removed": sum(1 for d in block_diffs if d.change_type == "removed"),
        "locked_suggestion": sum(1 for d in block_diffs if d.change_type == "locked_suggestion"),
    }
    summary_parts: list[str] = []
    if counts["added"]:
        summary_parts.append(f"Added {counts['added']} section(s)")
    if counts["updated"]:
        titles = ", ".join(d.title for d in block_diffs if d.change_type == "updated")[:80]
        summary_parts.append(f"updated {counts['updated']} ({titles})")
    if counts["removed"]:
        summary_parts.append(f"removed {counts['removed']}")
    if counts["locked_suggestion"]:
        summary_parts.append(f"staged {counts['locked_suggestion']} suggestion(s) for locked section(s)")
    summary = "; ".join(summary_parts) if summary_parts else "No changes detected."

    from_ver = before.version if before is not None else 0
    return ReportVersionDiff(
        id=new_id("dif"),
        report_id=after.report_id,
        from_version=from_ver,
        to_version=after.version,
        run_id=run_id,
        trigger_reason=trigger_reason,
        summary=summary[:400],
        block_diffs=block_diffs,
        created_at=now or utcnow(),
    )


def apply_locked_suggestion_to_report(
    report: LivingReport,
    diff: ReportVersionDiff,
    slot_id: str,
    *,
    now: datetime | None = None,
) -> tuple[LivingReport, BlockDiff]:
    """Explicitly apply a user-approved `locked_suggestion` onto its locked block."""
    target_diff = next(
        (
            d
            for d in diff.block_diffs
            if d.slot_id == slot_id
            and d.change_type == "locked_suggestion"
            and d.status == "pending"
        ),
        None,
    )
    if target_diff is None:
        raise LookupError(f"no pending locked suggestion for slot '{slot_id}'")

    next_version = report.version + 1
    blocks = [b.model_copy(deep=True) for b in report.blocks]
    idx = next(
        (i for i, b in enumerate(blocks) if (b.slot_id or b.block_id) == slot_id or b.block_id == target_diff.block_id),
        None,
    )
    if idx is None:
        raise LookupError(f"block for slot '{slot_id}' not found")

    existing = blocks[idx]
    merged_payload = copy.deepcopy(existing.payload)
    if target_diff.proposed_payload:
        if existing.kind == BlockKind.PROS_CONS:
            from omni_bi.reports.patcher import _merge_pros_cons

            merged_payload = _merge_pros_cons(merged_payload, target_diff.proposed_payload)
        else:
            merged_payload.update(copy.deepcopy(target_diff.proposed_payload))
    merged_viz = list(existing.rich_viz_specs)
    seen_viz = {v.viz_id for v in merged_viz}
    for rv in target_diff.proposed_rich_viz:
        if rv.viz_id not in seen_viz:
            merged_viz.append(rv.model_copy(deep=True))
            seen_viz.add(rv.viz_id)
    if merged_viz:
        merged_payload["rich_viz_specs"] = [v.model_dump(mode="json") for v in merged_viz]

    merged_sources = list(dict.fromkeys([*existing.source_ids, *target_diff.new_source_ids]))
    blocks[idx] = existing.model_copy(
        update={
            "payload": merged_payload,
            "rich_viz_specs": merged_viz,
            "source_ids": merged_sources,
            "updated_in_version": next_version,
        }
    )
    updated_report = report.model_copy(
        update={"version": next_version, "blocks": blocks, "updated_at": now or utcnow()}
    )
    return updated_report, target_diff.model_copy(update={"status": "applied"})


def merge_locked_suggestion_diffs(
    existing_blocks: Sequence[BlockDiff],
    incoming_blocks: Sequence[BlockDiff],
) -> tuple[list[BlockDiff], str]:
    """Merge consecutive locked-slot-only diffs at the same `from_version == to_version`.

    Prevents losing an earlier run's pending `locked_suggestion` when `report_version_diffs`'s
    `UNIQUE (report_id, from_version, to_version)` constraint is hit.
    """
    from omni_bi.reports.patcher import _merge_pros_cons

    merged: list[BlockDiff] = [b.model_copy(deep=True) for b in existing_blocks]
    for inc in incoming_blocks:
        if inc.change_type != "locked_suggestion":
            merged.append(inc.model_copy(deep=True))
            continue
        match_idx = next(
            (
                i
                for i, cur in enumerate(merged)
                if cur.slot_id == inc.slot_id
                and cur.change_type == "locked_suggestion"
                and cur.status == "pending"
            ),
            None,
        )
        if match_idx is None:
            merged.append(inc.model_copy(deep=True))
            continue

        cur = merged[match_idx]
        combined_sources = list(dict.fromkeys([*cur.new_source_ids, *inc.new_source_ids]))
        combined_viz = list(cur.proposed_rich_viz)
        seen_viz = {v.viz_id for v in combined_viz}
        for rv in inc.proposed_rich_viz:
            if rv.viz_id not in seen_viz:
                combined_viz.append(rv.model_copy(deep=True))
                seen_viz.add(rv.viz_id)

        combined_payload = copy.deepcopy(cur.proposed_payload or {})
        inc_payload = inc.proposed_payload or {}
        if any(k in (cur.proposed_payload or {}) for k in ("pros", "cons", "strengths", "risks")) or any(
            k in inc_payload for k in ("pros", "cons", "strengths", "risks")
        ):
            combined_payload = _merge_pros_cons(combined_payload, inc_payload)
        else:
            old_md = str(combined_payload.get("markdown") or "").strip()
            new_md = str(inc_payload.get("markdown") or "").strip()
            if old_md and new_md and new_md not in old_md:
                combined_payload["markdown"] = f"{old_md}\n\n---\n\n{new_md}"
            elif new_md and not old_md:
                combined_payload["markdown"] = new_md
            for k, v in inc_payload.items():
                if k != "markdown":
                    combined_payload[k] = copy.deepcopy(v)

        old_ex = (cur.after_excerpt or "").strip()
        new_ex = (inc.after_excerpt or "").strip()
        combined_ex = old_ex
        if new_ex and new_ex not in old_ex:
            combined_ex = f"{old_ex} | {new_ex}" if old_ex else new_ex

        old_why = cur.why_changed.strip()
        new_why = inc.why_changed.strip()
        combined_why = old_why
        if new_why and new_why not in old_why:
            combined_why = f"{old_why}; {new_why}"[:400] if old_why else new_why[:400]

        merged[match_idx] = cur.model_copy(
            update={
                "after_excerpt": combined_ex[:500] if combined_ex else None,
                "new_source_ids": combined_sources,
                "proposed_payload": combined_payload or None,
                "proposed_rich_viz": combined_viz,
                "why_changed": combined_why,
            }
        )

    pending = sum(1 for d in merged if d.change_type == "locked_suggestion" and d.status == "pending")
    non_lock = sum(1 for d in merged if d.change_type != "locked_suggestion")
    parts: list[str] = []
    if non_lock:
        parts.append(f"{non_lock} section update(s)")
    if pending:
        parts.append(f"staged {pending} suggestion(s) for locked section(s)")
    summary = "; ".join(parts) if parts else "No changes detected."
    return merged, summary[:400]
