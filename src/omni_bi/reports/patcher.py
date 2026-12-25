"""Pure-Python deterministic LivingReport patcher and Markdown/HTML exporters."""

from __future__ import annotations

import copy
import html
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from omni_bi.models import utcnow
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


def apply_report_patches(
    report: LivingReport,
    patches: Sequence[ReportPatch],
    *,
    now: datetime | None = None,
) -> ReportPatchResult:
    """Apply incremental `ReportPatch` operations deterministically without mutating `report`.

    Only increments `report.version` when at least one block actually changes.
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

    for patch in patches:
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
                merged_payload = (
                    {**existing.payload, **copy.deepcopy(patch.payload)}
                    if patch.payload is not None
                    else existing.payload
                )
                blocks[idx] = existing.model_copy(
                    update={
                        "kind": patch.kind or existing.kind,
                        "title": patch.title or existing.title,
                        "payload": merged_payload,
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
            merged_payload = (
                {**existing.payload, **copy.deepcopy(patch.payload)}
                if patch.payload is not None
                else existing.payload
            )
            blocks[idx] = existing.model_copy(
                update={
                    "kind": patch.kind or existing.kind,
                    "title": patch.title or existing.title,
                    "payload": merged_payload,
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
    if block.source_ids:
        meta_parts.append(f"Sources: {', '.join(block.source_ids)}")
    lines.extend([f"_{' · '.join(meta_parts)}_", ""])
    return lines


def export_report_markdown(report: LivingReport) -> str:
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
    return "\n".join(lines).rstrip() + "\n"


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _html_block(block: ReportBlock) -> str:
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
        categories = [str(c) for c in (p.get("categories") or [])]
        series = [s for s in (p.get("series") or []) if isinstance(s, dict)]
        if categories and series:
            headers = [str(p.get("x_label") or "Category"), *(str(s.get("name") or "Series") for s in series)]
            ths = "".join(f"<th>{_esc(h)}</th>" for h in headers)
            parts.append(f"<table><thead><tr>{ths}</tr></thead><tbody>")
            for i, cat in enumerate(categories):
                tds = []
                for s in series:
                    vals = s.get("values") or []
                    val = vals[i] if i < len(vals) else None
                    tds.append(f"<td>{_esc('—' if val is None else val)}</td>")
                parts.append(f"<tr><td>{_esc(cat)}</td>{''.join(tds)}</tr>")
            parts.append("</tbody></table>")
        elif p.get("summary"):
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

    if block.source_ids:
        parts.append(f'<div class="sources">Sources: {_esc(", ".join(block.source_ids))}</div>')
    parts.append("</section>")
    return "\n".join(parts)


def export_report_html(report: LivingReport) -> str:
    """Render a `LivingReport` to self-contained, XSS-escaped editorial HTML."""
    blocks_html = "\n".join(_html_block(b) for b in _reindex(report.blocks))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(report.title)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; color: #1a1f24; background: #f8f9fa; margin: 0; padding: 32px 16px; line-height: 1.55; }}
  main {{ max-width: 960px; margin: 0 auto; }}
  header {{ margin-bottom: 24px; border-bottom: 1px solid #d8dee4; padding-bottom: 16px; }}
  .meta {{ color: #57606a; font-size: 0.9rem; }}
  .block {{ background: #fff; border: 1px solid #d8dee4; border-radius: 10px; padding: 20px; margin-bottom: 16px; }}
  .block-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 12px; }}
  .block-head h2 {{ margin: 0; font-size: 1.15rem; }}
  .badge {{ font-size: 0.75rem; color: #6e5210; background: #f5ecd6; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }}
  .kpi {{ border: 1px solid #e5e9ee; border-radius: 8px; padding: 12px; }}
  .kpi-label {{ font-size: 0.8rem; color: #57606a; }}
  .kpi-value {{ font-size: 1.35rem; font-weight: 600; font-variant-numeric: tabular-nums; margin-top: 4px; }}
  .kpi-note {{ font-size: 0.78rem; color: #57606a; margin-top: 2px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 8px 0; font-size: 0.92rem; }}
  th, td {{ border-bottom: 1px solid #e5e9ee; text-align: left; padding: 8px 10px; }}
  th {{ color: #57606a; font-weight: 600; }}
  .pros-cons {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  .pros {{ border-left: 3px solid #1a7f37; padding-left: 12px; }}
  .cons {{ border-left: 3px solid #cf222e; padding-left: 12px; }}
  .sources {{ margin-top: 12px; font-size: 0.8rem; color: #57606a; }}
  @media (max-width: 640px) {{ .pros-cons {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<main>
<header>
  <h1>{_esc(report.title)}</h1>
  <div class="meta">Subject: {_esc(report.subject)} &middot; Pack: {_esc(report.pack_id)} &middot; Version v{report.version} &middot; Updated {_esc(f"{report.updated_at:%Y-%m-%d %H:%M} UTC")}</div>
</header>
{blocks_html}
</main>
</body>
</html>
"""
