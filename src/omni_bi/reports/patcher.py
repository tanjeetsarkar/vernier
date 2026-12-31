"""Pure-Python deterministic LivingReport patcher and Markdown/HTML exporters."""

from __future__ import annotations

import copy
import html
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.models import utcnow
from omni_bi.reports.block_matcher import resolve_patch_operation
from omni_bi.reports.chart_svg import render_legacy_chart_svg, render_rich_viz_svg
from omni_bi.reports.fact_check import FactCheckAppendix
from omni_bi.reports.models import (
    BlockKind,
    LivingReport,
    ReportBlock,
    ReportPatch,
    ReportPatchResult,
)


def _merge_unique(existing: Sequence[str], added: Sequence[str]) -> list[str]:
    return list(dict.fromkeys([*existing, *(item for item in added if item)]))


def _reindex(blocks: list[ReportBlock]) -> list[ReportBlock]:
    ordered = sorted(blocks, key=lambda b: b.order)
    return [b.model_copy(update={"order": idx}) for idx, b in enumerate(ordered)]


def _upsert_matrix_row(block: ReportBlock, payload: dict[str, Any]) -> dict[str, Any]:
    if block.kind != BlockKind.COMPARISON_MATRIX:
        raise ValueError(
            f"upsert_matrix_row target {block.block_id!r} has kind {block.kind!r}, "
            "expected 'comparison_matrix'"
        )
    data = copy.deepcopy(block.payload)
    entities = data.get("entities")
    if not isinstance(entities, list) or len(entities) < 2:
        raise ValueError(f"comparison_matrix {block.block_id!r} is missing valid entities")

    group_name = str(payload.get("group") or "Comparison").strip() or "Comparison"
    candidate_row = payload.get("row")
    raw_row: dict[str, Any] = candidate_row if isinstance(candidate_row, dict) else payload
    label = str(raw_row.get("label") or "").strip()
    values = raw_row.get("values")
    if not label:
        raise ValueError("upsert_matrix_row requires a non-empty row label")
    if not isinstance(values, list) or len(values) != len(entities):
        got = len(values) if isinstance(values, list) else None
        raise ValueError(
            f"row {label!r} has {got} values; expected {len(entities)} matching entities"
        )
    row_obj: dict[str, Any] = {"label": label, "values": copy.deepcopy(values)}
    if "winner_idx" in raw_row and raw_row["winner_idx"] is not None:
        winner_idx = int(raw_row["winner_idx"])
        if winner_idx < 0 or winner_idx >= len(entities):
            raise ValueError(f"row {label!r}: winner_idx {winner_idx} out of range")
        row_obj["winner_idx"] = winner_idx

    groups = data.setdefault("groups", [])
    if not isinstance(groups, list):
        raise ValueError(f"comparison_matrix {block.block_id!r} has invalid groups")

    target_group: dict[str, Any] | None = None
    for grp in groups:
        if isinstance(grp, dict) and str(grp.get("group") or "").strip().lower() == group_name.lower():
            target_group = grp
            break
    if target_group is None:
        target_group = {"group": group_name, "rows": []}
        groups.append(target_group)

    rows = target_group.setdefault("rows", [])
    for idx, existing_row in enumerate(rows):
        if (
            isinstance(existing_row, dict)
            and str(existing_row.get("label") or "").strip().lower() == label.lower()
        ):
            rows[idx] = row_obj
            return data
    rows.append(row_obj)
    return data


def _merge_pros_cons_list(existing: Sequence[Any], incoming: Sequence[Any]) -> list[Any]:
    merged: list[Any] = [copy.deepcopy(item) for item in existing if _item_text(item)]
    seen = {_item_text(item).lower() for item in merged}
    for entry in incoming:
        key = _item_text(entry).lower()
        if not key or key in seen:
            continue
        merged.append(copy.deepcopy(entry))
        seen.add(key)
    return merged


def _merge_pros_cons(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(existing)
    pro_key = "pros" if "pros" in existing or "strengths" not in existing else "strengths"
    con_key = "cons" if "cons" in existing or "risks" not in existing else "risks"

    incoming_pros = [
        *(incoming.get("pros") or []),
        *(incoming.get("strengths") or []),
    ]
    incoming_cons = [
        *(incoming.get("cons") or []),
        *(incoming.get("risks") or []),
    ]
    if incoming_pros or pro_key in existing:
        existing_pros = [
            *(existing.get("pros") or []),
            *(existing.get("strengths") or []),
        ]
        data[pro_key] = _merge_pros_cons_list(existing_pros, incoming_pros)
    if incoming_cons or con_key in existing:
        existing_cons = [
            *(existing.get("cons") or []),
            *(existing.get("risks") or []),
        ]
        data[con_key] = _merge_pros_cons_list(existing_cons, incoming_cons)

    for k, v in incoming.items():
        if k not in ("pros", "strengths", "cons", "risks"):
            data[k] = copy.deepcopy(v)
    return data


def _merge_comparison_matrix(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    raw_in_entities = incoming.get("entities")
    raw_in_groups = incoming.get("groups")
    in_entities: list[Any] = raw_in_entities if isinstance(raw_in_entities, list) else []
    in_groups: list[Any] = raw_in_groups if isinstance(raw_in_groups, list) else []
    if not in_entities and not in_groups:
        return {**copy.deepcopy(existing), **copy.deepcopy(incoming)}

    data = copy.deepcopy(existing)
    merged_entities = [str(e) for e in (data.get("entities") or []) if str(e).strip()]
    entity_idx: dict[str, int] = {e.lower(): i for i, e in enumerate(merged_entities)}

    in_col_map: dict[int, int] = {}
    if in_entities:
        for inc_i, raw_name in enumerate(in_entities):
            name = str(raw_name).strip()
            if not name:
                continue
            low = name.lower()
            if low not in entity_idx:
                entity_idx[low] = len(merged_entities)
                merged_entities.append(name)
            in_col_map[inc_i] = entity_idx[low]
    else:
        for i in range(len(merged_entities)):
            in_col_map[i] = i

    width = len(merged_entities)
    data["entities"] = merged_entities
    groups = data.get("groups")
    if not isinstance(groups, list):
        groups = []
    data["groups"] = groups

    # Pad existing rows to the expanded entity width.
    for grp in groups:
        if not isinstance(grp, dict):
            continue
        for row in grp.get("rows") or []:
            if (
                isinstance(row, dict)
                and isinstance(row.get("values"), list)
                and len(row["values"]) < width
            ):
                row["values"].extend([None] * (width - len(row["values"])))

    if in_groups:
        for in_grp in in_groups:
            if not isinstance(in_grp, dict):
                continue
            g_name = str(in_grp.get("group") or "Comparison").strip() or "Comparison"
            target_grp: dict[str, Any] | None = next(
                (
                    g
                    for g in groups
                    if isinstance(g, dict)
                    and str(g.get("group") or "").strip().lower() == g_name.lower()
                ),
                None,
            )
            if target_grp is None:
                target_grp = {"group": g_name, "rows": []}
                groups.append(target_grp)
            rows = target_grp.setdefault("rows", [])
            for in_row in in_grp.get("rows") or []:
                if not isinstance(in_row, dict):
                    continue
                label = str(in_row.get("label") or "").strip()
                if not label:
                    continue
                raw_vals = in_row.get("values")
                in_vals: list[Any] = raw_vals if isinstance(raw_vals, list) else []
                existing_row = next(
                    (
                        r
                        for r in rows
                        if isinstance(r, dict)
                        and str(r.get("label") or "").strip().lower() == label.lower()
                    ),
                    None,
                )
                if existing_row is not None:
                    values = list(existing_row.get("values") or [])
                    if len(values) < width:
                        values.extend([None] * (width - len(values)))
                    for inc_i, val in enumerate(in_vals):
                        if inc_i in in_col_map and val is not None:
                            values[in_col_map[inc_i]] = copy.deepcopy(val)
                    existing_row["values"] = values
                    raw_winner = in_row.get("winner_idx")
                    if raw_winner is not None and int(raw_winner) in in_col_map:
                        existing_row["winner_idx"] = in_col_map[int(raw_winner)]
                else:
                    values = [None] * width
                    for inc_i, val in enumerate(in_vals):
                        if inc_i in in_col_map:
                            values[in_col_map[inc_i]] = copy.deepcopy(val)
                    new_row: dict[str, Any] = {"label": label, "values": values}
                    raw_winner = in_row.get("winner_idx")
                    if raw_winner is not None and int(raw_winner) in in_col_map:
                        new_row["winner_idx"] = in_col_map[int(raw_winner)]
                    rows.append(new_row)

    for k, v in incoming.items():
        if k not in ("entities", "groups"):
            data[k] = copy.deepcopy(v)
    return data


def _merge_narrative(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = {**copy.deepcopy(existing), **copy.deepcopy(incoming)}
    if (
        "markdown" in incoming
        and not str(incoming["markdown"] or "").strip()
        and "markdown" in existing
    ):
        merged["markdown"] = existing["markdown"]
    if isinstance(existing.get("citations"), list) and isinstance(incoming.get("citations"), list):
        merged["citations"] = _merge_unique(
            [str(c) for c in existing["citations"]],
            [str(c) for c in incoming["citations"]],
        )
    return merged


def _merge_block_payload(existing: ReportBlock, incoming: dict[str, Any] | None) -> dict[str, Any]:
    if incoming is None:
        return existing.payload
    if existing.kind == BlockKind.PROS_CONS:
        return _merge_pros_cons(existing.payload, incoming)
    if existing.kind == BlockKind.COMPARISON_MATRIX:
        return _merge_comparison_matrix(existing.payload, incoming)
    if existing.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        return _merge_narrative(existing.payload, incoming)
    return {**copy.deepcopy(existing.payload), **copy.deepcopy(incoming)}


def apply_report_patches(
    report: LivingReport,
    patches: Sequence[ReportPatch],
    *,
    now: datetime | None = None,
) -> ReportPatchResult:
    """Apply incremental `ReportPatch` operations deterministically without mutating `report`.

    Runs `resolve_patch_operation()` before appending to prevent duplicate singleton or
    overlapping-title blocks, and only increments `report.version` when a block changes.
    """
    if not patches:
        return ReportPatchResult(report=report.model_copy(deep=True))

    blocks: list[ReportBlock] = [b.model_copy(deep=True) for b in _reindex(report.blocks)]
    next_version = report.version + 1
    changed_ids: list[str] = []
    applied: list[ReportPatch] = []

    def index_of(block_id: str) -> int | None:
        for i, block in enumerate(blocks):
            if block.block_id == block_id:
                return i
        return None

    for raw_patch in patches:
        patch = resolve_patch_operation(report.model_copy(update={"blocks": blocks}), raw_patch)
        idx = index_of(patch.block_id)
        if patch.op == "append_block":
            if idx is None:
                if patch.kind is None:
                    raise ValueError(f"append_block {patch.block_id!r} requires kind")
                title = patch.title or patch.block_id.replace("_", " ").title()
                blocks.append(
                    ReportBlock(
                        block_id=patch.block_id,
                        kind=patch.kind,
                        title=title,
                        order=len(blocks),
                        payload=copy.deepcopy(patch.payload or {}),
                        source_ids=_merge_unique([], patch.source_ids),
                        updated_in_version=next_version,
                    )
                )
            else:
                existing = blocks[idx]
                blocks[idx] = existing.model_copy(
                    update={
                        "kind": patch.kind or existing.kind,
                        "title": patch.title or existing.title,
                        "payload": _merge_block_payload(existing, patch.payload),
                        "source_ids": _merge_unique(existing.source_ids, patch.source_ids),
                        "updated_in_version": next_version,
                    }
                )
            if patch.block_id not in changed_ids:
                changed_ids.append(patch.block_id)
            applied.append(patch)

        elif patch.op == "update_block":
            if idx is None:
                continue
            existing = blocks[idx]
            blocks[idx] = existing.model_copy(
                update={
                    "kind": patch.kind or existing.kind,
                    "title": patch.title or existing.title,
                    "payload": _merge_block_payload(existing, patch.payload),
                    "source_ids": _merge_unique(existing.source_ids, patch.source_ids),
                    "updated_in_version": next_version,
                }
            )
            if patch.block_id not in changed_ids:
                changed_ids.append(patch.block_id)
            applied.append(patch)

        elif patch.op == "upsert_matrix_row":
            if idx is None:
                continue
            existing = blocks[idx]
            new_payload = _upsert_matrix_row(existing, patch.payload or {})
            blocks[idx] = existing.model_copy(
                update={
                    "payload": new_payload,
                    "source_ids": _merge_unique(existing.source_ids, patch.source_ids),
                    "updated_in_version": next_version,
                }
            )
            if patch.block_id not in changed_ids:
                changed_ids.append(patch.block_id)
            applied.append(patch)

        elif patch.op == "remove_block":
            if idx is None:
                continue
            blocks.pop(idx)
            if patch.block_id not in changed_ids:
                changed_ids.append(patch.block_id)
            applied.append(patch)

    if not changed_ids:
        return ReportPatchResult(report=report.model_copy(deep=True))

    updated = report.model_copy(
        update={
            "version": next_version,
            "blocks": _reindex(blocks),
            "updated_at": now or utcnow(),
        }
    )
    return ReportPatchResult(report=updated, changed_block_ids=changed_ids, applied_patches=applied)


def _item_text(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("text") or entry.get("label") or "").strip()
    return str(entry).strip()


def _md_block(block: ReportBlock) -> list[str]:
    lines = [f"## {block.title}", ""]
    p = block.payload

    if block.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        body = str(p.get("markdown") or p.get("summary") or p.get("text") or "").strip()
        if body:
            lines.extend([body, ""])
    elif block.kind == BlockKind.KPI_STRIP:
        items = p.get("items") or []
        if items:
            lines.extend(["| Metric | Value | Note |", "| :--- | :--- | :--- |"])
            for item in items:
                if not isinstance(item, dict):
                    continue
                label = str(item.get("label") or "")
                value = str(item.get("value") or "")
                note = str(item.get("delta_label") or item.get("meaning") or "")
                lines.append(f"| {label} | {value} | {note} |")
            lines.append("")
    elif block.kind == BlockKind.COMPARISON_MATRIX:
        entities = [str(e) for e in (p.get("entities") or [])]
        for group in p.get("groups") or []:
            if not isinstance(group, dict):
                continue
            g_name = str(group.get("group") or "Comparison")
            lines.extend([f"### {g_name}", ""])
            if entities:
                header = "| Attribute | " + " | ".join(entities) + " |"
                sep = "| :--- | " + " | ".join(":---" for _ in entities) + " |"
                lines.extend([header, sep])
                for row in group.get("rows") or []:
                    if not isinstance(row, dict):
                        continue
                    vals = [str(v) if v is not None else "—" for v in (row.get("values") or [])]
                    lines.append(f"| {row.get('label', '')} | " + " | ".join(vals) + " |")
                lines.append("")
    elif block.kind == BlockKind.CHART:
        categories = [str(c) for c in (p.get("categories") or [])]
        series = [s for s in (p.get("series") or []) if isinstance(s, dict)]
        if categories and series:
            headers = [str(p.get("x_label") or "Category"), *(str(s.get("name") or "Series") for s in series)]
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("| " + " | ".join(":---" for _ in headers) + " |")
            for i, cat in enumerate(categories):
                row_vals = []
                for s in series:
                    vals = s.get("values") or []
                    val = vals[i] if i < len(vals) else None
                    row_vals.append("—" if val is None else str(val))
                lines.append(f"| {cat} | " + " | ".join(row_vals) + " |")
            lines.append("")
        elif p.get("summary"):
            lines.extend([str(p["summary"]), ""])
    elif block.kind == BlockKind.PROS_CONS:
        pros = [_item_text(x) for x in (p.get("pros") or p.get("strengths") or [])]
        cons = [_item_text(x) for x in (p.get("cons") or p.get("risks") or [])]
        lines.extend(["### Strengths", ""])
        lines.extend([f"- {t}" for t in pros if t] or ["- None recorded"])
        lines.extend(["", "### Risks & Cons", ""])
        lines.extend([f"- {t}" for t in cons if t] or ["- None recorded"])
        lines.append("")
    elif block.kind == BlockKind.ONTOLOGY_SNAPSHOT:
        nodes = p.get("nodes") or []
        for node in nodes:
            if isinstance(node, dict):
                lines.append(f"- **{node.get('label', '')}** ({node.get('entity_type', 'Entity')})")
        if nodes:
            lines.append("")

    meta_parts: list[str] = [f"v{block.updated_in_version}"]
    if block.rich_viz_specs:
        for rv in block.rich_viz_specs:
            if rv.data:
                keys = list(rv.data[0].keys())[:8]
                lines.extend([f"### {rv.title} (`{rv.viz_type}`)", ""])
                lines.append("| " + " | ".join(keys) + " |")
                lines.append("| " + " | ".join(":---" for _ in keys) + " |")
                for row in rv.data[:25]:
                    lines.append("| " + " | ".join(str(row.get(k, "—")) for k in keys) + " |")
                lines.append("")
    if block.source_ids:
        meta_parts.append(f"Sources: {', '.join(block.source_ids)}")
    lines.extend([f"_{' · '.join(meta_parts)}_", ""])
    return lines


def _appendix_markdown(appendix: FactCheckAppendix) -> list[str]:
    lines = ["---", "", f"## {appendix.title}", ""]
    if appendix.latest_diff_summary:
        lines.extend([f"**Latest Change Summary:** {appendix.latest_diff_summary}", ""])
    if appendix.uncertainty_flags:
        lines.extend(
            [f"**Coverage & Caveat Flags:** {', '.join(f'`{f}`' for f in appendix.uncertainty_flags)}", ""]
        )
    if appendix.runs:
        lines.extend(["### Run Lineage", "", "| Version | Run ID | Prompt | Rows | Sampled |", "| :--- | :--- | :--- | :--- | :--- |"])
        for run in appendix.runs:
            ver = f"v{run.version}" if run.version is not None else "—"
            rows = f"{run.rows_analyzed}/{run.total_rows}" if run.rows_analyzed is not None or run.total_rows is not None else "—"
            lines.append(f"| {ver} | `{run.run_id}` | {run.prompt.replace('|', '/')} | {rows} | {'Yes' if run.sampled else 'No'} |")
        lines.append("")
    if appendix.queries:
        lines.extend(["### SQL Queries & Backing Snapshots", ""])
        for idx, q in enumerate(appendix.queries, 1):
            meta_bits: list[str] = []
            if q.snapshot_id:
                meta_bits.append(f"Snapshot: `{q.snapshot_id}`")
            if q.source_ids:
                meta_bits.append(f"Sources: {', '.join(f'`{s}`' for s in q.source_ids)}")
            if q.sections:
                meta_bits.append(f"Sections: {', '.join(q.sections)}")
            if q.row_count is not None:
                meta_bits.append(f"Rows: {q.row_count}")
            lines.append(f"**Query {idx}**" + (f" — {' · '.join(meta_bits)}" if meta_bits else ""))
            lines.extend(["", "```sql", q.sql, "```", ""])
    if appendix.citations:
        lines.extend(["### Cited Sources & Archived Excerpts", "", "| ID | Kind | Title | Snapshot / Hash | Source URL | Fetched (UTC) | Sections |", "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |"])
        for c in appendix.citations:
            ref_hash = c.snapshot_id or (c.content_hash[:12] if c.content_hash else "—")
            url_str = c.source_uri or "—"
            fetched = c.ingested_at or "—"
            secs = ", ".join(c.sections) if c.sections else "—"
            lines.append(
                f"| `{c.citation_id}` | {c.kind} | {c.title.replace('|', '/')} | `{ref_hash}` | {url_str.replace('|', '/')} | {fetched} | {secs.replace('|', '/')} |"
            )
        lines.append("")
        quoted = [c for c in appendix.citations if c.excerpt]
        for c in quoted:
            snippet = (c.excerpt or "").strip().replace("\n", " ")[:400]
            lines.append(f"- **`{c.citation_id}`** ({c.title}): > {snippet}")
        if quoted:
            lines.append("")
    if not appendix.queries and not appendix.citations and not appendix.runs:
        lines.extend(["_No SQL queries, snapshots, or cited sources recorded for this version._", ""])
    return lines


def export_report_markdown(
    report: LivingReport,
    *,
    appendix: FactCheckAppendix | None = None,
) -> str:
    """Render a `LivingReport` to portable, human-readable GitHub-Flavored Markdown."""
    lines = [
        f"# {report.title}",
        "",
        f"**Subject:** {report.subject} · **Pack:** `{report.pack_id}` · "
        f"**Version:** v{report.version} · **Updated:** {report.updated_at:%Y-%m-%d %H:%M} UTC",
        "",
    ]
    if report.covered_facets:
        lines.extend([f"**Covered facets:** {', '.join(report.covered_facets)}", ""])
    for block in _reindex(report.blocks):
        lines.extend(_md_block(block))
    if appendix is not None:
        lines.extend(_appendix_markdown(appendix))
    return "\n".join(lines).rstrip() + "\n"


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _safe_href(uri: str | None) -> str | None:
    if not uri:
        return None
    stripped = uri.strip()
    return stripped if stripped.startswith(("http://", "https://")) else None


def _html_block(block: ReportBlock, *, max_chart_rows: int = 100) -> str:
    p = block.payload
    parts: list[str] = [f'<section class="block" id="block-{_esc(block.block_id)}">']
    parts.append(
        f'<div class="block-head"><h2>{_esc(block.title)}</h2>'
        f'<span class="badge">Updated in v{block.updated_in_version}</span></div>'
    )

    if block.kind in (BlockKind.EXECUTIVE_SUMMARY, BlockKind.NARRATIVE_SECTION):
        body = str(p.get("markdown") or p.get("summary") or p.get("text") or "").strip()
        for para in body.split("\n\n"):
            text = para.strip()
            if text:
                parts.append(f"<p>{_esc(text).replace(chr(10), '<br>')}</p>")
    elif block.kind == BlockKind.KPI_STRIP:
        items = [i for i in (p.get("items") or []) if isinstance(i, dict)]
        parts.append('<div class="kpi-grid">')
        for item in items:
            note = str(item.get("delta_label") or item.get("meaning") or "")
            note_html = f'<div class="kpi-note">{_esc(note)}</div>' if note else ""
            parts.append(
                f'<div class="kpi"><div class="kpi-label">{_esc(item.get("label"))}</div>'
                f'<div class="kpi-value">{_esc(item.get("value"))}</div>{note_html}</div>'
            )
        parts.append("</div>")
    elif block.kind == BlockKind.COMPARISON_MATRIX:
        entities = [str(e) for e in (p.get("entities") or [])]
        for group in p.get("groups") or []:
            if not isinstance(group, dict):
                continue
            parts.append(f'<h3>{_esc(group.get("group") or "Comparison")}</h3>')
            if entities:
                ths = "".join(f"<th>{_esc(e)}</th>" for e in entities)
                parts.append(f"<table><thead><tr><th>Attribute</th>{ths}</tr></thead><tbody>")
                for row in group.get("rows") or []:
                    if not isinstance(row, dict):
                        continue
                    tds = "".join(
                        f"<td>{_esc('—' if v is None else v)}</td>"
                        for v in (row.get("values") or [])
                    )
                    parts.append(f"<tr><td>{_esc(row.get('label'))}</td>{tds}</tr>")
                parts.append("</tbody></table>")
    elif block.kind == BlockKind.CHART:
        if not block.rich_viz_specs:
            legacy_svg = render_legacy_chart_svg(block.title, p)
            if legacy_svg:
                parts.append(f'<div class="viz-frame">{legacy_svg}</div>')
        categories = [str(c) for c in (p.get("categories") or (p.get("xAxis") or {}).get("data") or [])]
        series = [s for s in (p.get("series") or []) if isinstance(s, dict)]
        if categories and series and not block.rich_viz_specs:
            headers = [str(p.get("x_label") or "Category"), *(str(s.get("name") or "Series") for s in series)]
            ths = "".join(f"<th>{_esc(h)}</th>" for h in headers)
            parts.append(f"<table><thead><tr>{ths}</tr></thead><tbody>")
            for i, cat in enumerate(categories[:50]):
                tds = []
                for s in series:
                    vals = s.get("values") or s.get("data") or []
                    val = vals[i] if i < len(vals) else None
                    tds.append(f"<td>{_esc('—' if val is None else val)}</td>")
                parts.append(f"<tr><td>{_esc(cat)}</td>{''.join(tds)}</tr>")
            parts.append("</tbody></table>")
        elif p.get("summary") and not block.rich_viz_specs:
            parts.append(f"<p>{_esc(p['summary'])}</p>")
    elif block.kind == BlockKind.PROS_CONS:
        pros = [_item_text(x) for x in (p.get("pros") or p.get("strengths") or []) if _item_text(x)]
        cons = [_item_text(x) for x in (p.get("cons") or p.get("risks") or []) if _item_text(x)]
        pros_li = "".join(f"<li>{_esc(t)}</li>" for t in pros) or "<li>None recorded</li>"
        cons_li = "".join(f"<li>{_esc(t)}</li>" for t in cons) or "<li>None recorded</li>"
        parts.append(
            '<div class="pros-cons">'
            f'<div class="pros"><h3>Strengths</h3><ul>{pros_li}</ul></div>'
            f'<div class="cons"><h3>Risks &amp; Cons</h3><ul>{cons_li}</ul></div>'
            "</div>"
        )
    elif block.kind == BlockKind.ONTOLOGY_SNAPSHOT:
        nodes = [n for n in (p.get("nodes") or []) if isinstance(n, dict)]
        lis = "".join(
            f"<li><strong>{_esc(n.get('label'))}</strong> ({_esc(n.get('entity_type') or 'Entity')})</li>"
            for n in nodes
        )
        parts.append(f"<ul>{lis}</ul>")

    # Render Phase 3 RichVizSpecs inline as crisp zero-JS vector SVGs (fixes Phase 3 HTML gap).
    visible_specs = (
        [rv for rv in block.rich_viz_specs if rv.viz_type != "kpi_sparkline_grid"]
        if block.kind == BlockKind.KPI_STRIP
        else [rv for rv in block.rich_viz_specs if rv.viz_type != "comparison_matrix"]
        if block.kind == BlockKind.COMPARISON_MATRIX
        else list(block.rich_viz_specs)
    )
    for rv in visible_specs:
        svg = render_rich_viz_svg(rv, max_rows=max_chart_rows)
        meta_bits: list[str] = [f"type: {rv.viz_type}"]
        if rv.snapshot_id:
            meta_bits.append(f"snapshot: {rv.snapshot_id}")
        if rv.source_ids:
            meta_bits.append(f"sources: {', '.join(rv.source_ids)}")
        parts.append(
            f'<figure class="viz-frame">{svg}'
            f'<figcaption class="viz-cap">{_esc(" · ".join(meta_bits))}</figcaption></figure>'
        )

    if block.source_ids:
        parts.append(f'<div class="sources">Sources: {_esc(", ".join(block.source_ids))}</div>')
    parts.append("</section>")
    return "\n".join(parts)


def render_appendix_html(appendix: FactCheckAppendix) -> str:
    """Render an XSS-escaped Fact-Check Appendix HTML section (reusable for Living Brief & Decision)."""
    parts = ['<section class="block appendix" id="fact-check-appendix">']
    parts.append(f'<div class="block-head"><h2>{_esc(appendix.title)}</h2><span class="badge">Verification</span></div>')
    if appendix.latest_diff_summary:
        parts.append(f"<p><strong>Latest Change Summary:</strong> {_esc(appendix.latest_diff_summary)}</p>")
    if appendix.uncertainty_flags:
        flags_html = " ".join(f'<span class="flag">{_esc(f)}</span>' for f in appendix.uncertainty_flags)
        parts.append(f'<p><strong>Caveats:</strong> {flags_html}</p>')

    if appendix.runs:
        parts.append("<h3>Run Lineage</h3><table><thead><tr><th>Version</th><th>Run ID</th><th>Prompt</th><th>Rows</th><th>Sampled</th></tr></thead><tbody>")
        for run in appendix.runs:
            ver = f"v{run.version}" if run.version is not None else "—"
            rows = f"{run.rows_analyzed}/{run.total_rows}" if run.rows_analyzed is not None or run.total_rows is not None else "—"
            parts.append(
                f"<tr><td>{_esc(ver)}</td><td><code>{_esc(run.run_id)}</code></td>"
                f"<td>{_esc(run.prompt)}</td><td>{_esc(rows)}</td><td>{'Yes' if run.sampled else 'No'}</td></tr>"
            )
        parts.append("</tbody></table>")

    if appendix.queries:
        parts.append("<h3>SQL Queries &amp; Backing Snapshots</h3>")
        for idx, q in enumerate(appendix.queries, 1):
            meta_bits: list[str] = []
            if q.snapshot_id:
                meta_bits.append(f"Snapshot: {q.snapshot_id}")
            if q.source_ids:
                meta_bits.append(f"Sources: {', '.join(q.source_ids)}")
            if q.sections:
                meta_bits.append(f"Sections: {', '.join(q.sections)}")
            if q.row_count is not None:
                meta_bits.append(f"Rows: {q.row_count}")
            meta_line = f' <span class="sources">{_esc(" · ".join(meta_bits))}</span>' if meta_bits else ""
            parts.append(f'<div class="query-item"><p><strong>Query {idx}</strong>{meta_line}</p><pre class="sql-box">{_esc(q.sql)}</pre></div>')

    if appendix.citations:
        parts.append("<h3>Cited Sources &amp; Archived Excerpts</h3><table><thead><tr><th>ID</th><th>Kind</th><th>Title</th><th>Snapshot / Hash</th><th>Fetched (UTC)</th><th>Sections</th></tr></thead><tbody>")
        for c in appendix.citations:
            ref_hash = c.snapshot_id or (c.content_hash[:12] if c.content_hash else "—")
            href = _safe_href(c.source_uri)
            title_html = f'<a href="{_esc(href)}" target="_blank" rel="noreferrer">{_esc(c.title)}</a>' if href else _esc(c.title)
            parts.append(
                f"<tr><td><code>{_esc(c.citation_id)}</code></td><td>{_esc(c.kind)}</td>"
                f"<td>{title_html}</td><td><code>{_esc(ref_hash)}</code></td>"
                f"<td>{_esc(c.ingested_at or '—')}</td><td>{_esc(', '.join(c.sections) or '—')}</td></tr>"
            )
        parts.append("</tbody></table>")
        quoted = [c for c in appendix.citations if c.excerpt]
        for c in quoted:
            parts.append(
                f'<blockquote class="excerpt"><strong>{_esc(c.citation_id)}</strong> ({_esc(c.title)}): {_esc((c.excerpt or "")[:400])}</blockquote>'
            )

    if not appendix.queries and not appendix.citations and not appendix.runs:
        parts.append("<p class=\"sources\">No SQL queries, snapshots, or cited sources recorded for this version.</p>")
    parts.append("</section>")
    return "\n".join(parts)


def export_report_html(
    report: LivingReport,
    *,
    appendix: FactCheckAppendix | None = None,
    for_pdf: bool = False,
    max_chart_rows: int = 100,
) -> str:
    """Render a `LivingReport` to self-contained, XSS-escaped editorial HTML (with inline SVGs)."""
    blocks_html = "\n".join(
        _html_block(b, max_chart_rows=max_chart_rows) for b in _reindex(report.blocks)
    )
    appendix_html = render_appendix_html(appendix) if appendix is not None else ""
    safe_title_css = (
        report.title.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    )
    page_css = (
        f"""
  @page {{
    size: A4;
    margin: 18mm 14mm 18mm 14mm;
    @top-left {{ content: "{safe_title_css} · v{report.version}"; font-size: 8pt; color: #57606a; }}
    @bottom-left {{ content: "Vernier Fact-Check Export"; font-size: 8pt; color: #57606a; }}
    @bottom-right {{ content: "Page " counter(page) " of " counter(pages); font-size: 8pt; color: #57606a; }}
  }}
  body {{ background: #ffffff; padding: 0; font-size: 10pt; }}
  main {{ max-width: none; }}
  .block {{ break-inside: avoid; page-break-inside: avoid; border-color: #d0d7de; }}
  .viz-frame svg {{ width: 100%; height: auto; }}
  thead {{ display: table-header-group; }}
  tr {{ break-inside: avoid; page-break-inside: avoid; }}
  .appendix {{ break-before: page; page-break-before: always; }}"""
        if for_pdf
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(report.title)}</title>
<style>
  body {{ font-family: "Liberation Sans", "DejaVu Sans", system-ui, -apple-system, sans-serif; color: #1a1f24; background: #f8f9fa; margin: 0; padding: 32px 16px; line-height: 1.5; }}
  main {{ max-width: 960px; margin: 0 auto; }}
  header {{ margin-bottom: 20px; border-bottom: 2px solid #0f766e; padding-bottom: 12px; }}
  header h1 {{ margin: 0 0 6px 0; font-size: 1.6rem; color: #1a1f24; }}
  .meta {{ color: #57606a; font-size: 0.88rem; }}
  .block {{ background: #fff; border: 1px solid #d8dee4; border-radius: 8px; padding: 16px 18px; margin-bottom: 14px; }}
  .block-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 10px; }}
  .block-head h2 {{ margin: 0; font-size: 1.12rem; color: #1a1f24; }}
  .badge {{ font-size: 0.72rem; color: #6e5210; background: #f5ecd6; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
  .flag {{ font-size: 0.72rem; color: #9a3412; background: #ffedd5; padding: 2px 7px; border-radius: 999px; font-family: monospace; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }}
  .kpi {{ border: 1px solid #e5e9ee; border-radius: 6px; padding: 10px; background: #fcfcfd; }}
  .kpi-label {{ font-size: 0.78rem; color: #57606a; }}
  .kpi-value {{ font-size: 1.25rem; font-weight: 700; font-variant-numeric: tabular-nums; margin-top: 3px; }}
  .kpi-note {{ font-size: 0.75rem; color: #57606a; margin-top: 2px; }}
  .viz-frame {{ margin: 12px 0; padding: 0; }}
  .viz-frame svg {{ display: block; max-width: 100%; height: auto; }}
  .viz-cap {{ font-size: 0.74rem; color: #57606a; margin-top: 4px; font-family: monospace; }}
  table {{ width: 100%; border-collapse: collapse; margin: 8px 0; font-size: 0.85rem; table-layout: fixed; word-wrap: break-word; }}
  th, td {{ border-bottom: 1px solid #e5e9ee; text-align: left; padding: 6px 8px; vertical-align: top; }}
  th {{ color: #57606a; font-weight: 600; background: #f6f8fa; }}
  code {{ font-family: "DejaVu Sans Mono", ui-monospace, monospace; font-size: 0.82em; background: #f3f4f6; padding: 1px 4px; border-radius: 3px; }}
  .sql-box {{ background: #f6f8fa; border: 1px solid #d8dee4; border-radius: 6px; padding: 8px 10px; font-family: "DejaVu Sans Mono", ui-monospace, monospace; font-size: 0.78rem; white-space: pre-wrap; word-break: break-word; }}
  .excerpt {{ margin: 6px 0; border-left: 3px solid #0f766e; background: #f8fafc; padding: 6px 10px; font-size: 0.82rem; color: #374151; }}
  .pros-cons {{ display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }}
  .pros {{ border-left: 3px solid #1a7f37; padding-left: 10px; }}
  .cons {{ border-left: 3px solid #cf222e; padding-left: 10px; }}
  .sources {{ margin-top: 10px; font-size: 0.76rem; color: #57606a; word-break: break-word; }}
  @media (max-width: 640px) {{ .pros-cons {{ grid-template-columns: 1fr; }} }}{page_css}
</style>
</head>
<body>
<main>
<header>
  <h1>{_esc(report.title)}</h1>
  <div class="meta">Subject: {_esc(report.subject)} &middot; Pack: {_esc(report.pack_id)} &middot; Version v{report.version} &middot; Updated {_esc(f"{report.updated_at:%Y-%m-%d %H:%M} UTC")}</div>
</header>
{blocks_html}
{appendix_html}
</main>
</body>
</html>
"""
