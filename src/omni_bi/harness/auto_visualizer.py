"""Deterministic fallback visualizer guaranteeing every completed run emits a ViewSpec.

Reuses the existing visualizer plugins (`kpi_strip`, `chart`, `table`, `brief`) so every
synthesized spec is validated against the exact Pydantic contract rendered by the frontend.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from omni_bi.digest import fmt_number
from omni_bi.harness.prompts import PLAN_HEADER
from omni_bi.models import ViewSpec
from omni_bi.plugins.visualizers.brief_spec import BriefInput, BriefVisualizer
from omni_bi.plugins.visualizers.chart_spec import ChartInput, ChartVisualizer, Series
from omni_bi.plugins.visualizers.kpi_strip_spec import KpiStripVisualizer
from omni_bi.plugins.visualizers.table_spec import TableInput, TableVisualizer
from omni_bi.redact import redact_text
from omni_bi.view_models import KpiItem, KpiStripSpec

MAX_CHART_POINTS = 100
MAX_CHART_SERIES = 6
MAX_TABLE_ROWS = 500
MAX_BRIEF_CHARS = 20_000

_TEMPORAL_RE = re.compile(
    r"^(?:\d{4}(?:[-/](?:0[1-9]|1[0-2])(?:[-/](?:0[1-9]|[12]\d|3[01]))?"
    r"(?:[T ][\d:.+Z-]+)?)?|\d{4}\s*Q[1-4]|Q[1-4](?:\s+\d{4})?)$",
    re.IGNORECASE,
)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _to_float(value: Any) -> float | None:
    return float(value) if _is_number(value) else None


def _clean_cell(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _human_label(name: str) -> str:
    cleaned = re.sub(r"[_-]+", " ", name).strip()
    return (cleaned[:1].upper() + cleaned[1:]) if cleaned else "Metric"


def _format_kpi_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if _is_number(value):
        return fmt_number(float(value))[:40]
    if isinstance(value, float) and not math.isfinite(value):
        return "—"
    return str(value)[:40]


def _is_temporal_value(value: Any) -> bool:
    return isinstance(value, str) and bool(_TEMPORAL_RE.match(value.strip()))


def _numeric_col_indices(cols: list[str], rows: list[list[Any]]) -> list[int]:
    strict: list[int] = []
    mixed: list[int] = []
    for i in range(len(cols)):
        non_null = [r[i] for r in rows if i < len(r) and r[i] is not None]
        if not non_null:
            continue
        num_count = sum(1 for v in non_null if _is_number(v))
        if num_count == len(non_null):
            strict.append(i)
        elif num_count > 0:
            mixed.append(i)
    return strict or mixed


def _has_numeric_column(cols: list[str], rows: list[list[Any]]) -> bool:
    return bool(_numeric_col_indices(cols, rows))


def _pick_chart_axes(cols: list[str], rows: list[list[Any]]) -> tuple[int | None, list[int]]:
    num_idxs = _numeric_col_indices(cols, rows)
    num_set = set(num_idxs)
    non_num = [i for i in range(len(cols)) if i not in num_set]
    temporal = [
        i
        for i in non_num
        if any(_is_temporal_value(r[i]) for r in rows if i < len(r))
    ]
    if temporal:
        cat_idx: int | None = temporal[0]
    elif non_num:
        cat_idx = non_num[0]
    elif len(cols) >= 2 and len(num_idxs) >= 2:
        cat_idx = 0
    else:
        cat_idx = None
    series_idxs = [i for i in num_idxs if i != cat_idx][:MAX_CHART_SERIES]
    if not series_idxs:
        series_idxs = num_idxs[:MAX_CHART_SERIES]
    return cat_idx, series_idxs


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


def _source_ids_from_sql(result: dict[str, Any]) -> list[str]:
    explicit = [str(s) for s in result.get("source_ids") or [] if s]
    datasets = [
        str(d["id"])
        for d in result.get("datasets") or []
        if isinstance(d, dict) and d.get("id")
    ]
    return _dedupe([*explicit, *datasets])


def _source_ids_from_docs(doc_snippets: list[dict[str, Any]]) -> list[str]:
    return _dedupe([str(d.get("doc_id") or d.get("id") or "") for d in doc_snippets if isinstance(d, dict)])


def _last_non_empty_sql(sql_results: list[dict[str, Any]]) -> dict[str, Any] | None:
    for entry in reversed(sql_results):
        cols = entry.get("columns")
        rows = entry.get("rows")
        if isinstance(cols, list) and cols and isinstance(rows, list) and rows:
            return entry
    return None


def _normalize_row(row: Any, width: int) -> list[Any]:
    items = list(row) if isinstance(row, list | tuple) else [row]
    cleaned = [_clean_cell(v) for v in items[:width]]
    if len(cleaned) < width:
        cleaned.extend([None] * (width - len(cleaned)))
    return cleaned


def _kpi_from_row(
    run_id: str, title: str, cols: list[str], row: list[Any], source_ids: list[str]
) -> ViewSpec:
    normalized = _normalize_row(row, len(cols))
    items = [
        KpiItem(
            label=_human_label(col)[:80],
            value=_format_kpi_value(val),
            raw_value=_to_float(val),
        )
        for col, val in zip(cols, normalized, strict=True)
    ]
    view = KpiStripVisualizer().build_spec(run_id, KpiStripSpec(items=items))
    return view.model_copy(update={"title": title, "source_ids": source_ids})


def _chart_from_rows(
    run_id: str, title: str, cols: list[str], rows: list[list[Any]], source_ids: list[str]
) -> ViewSpec:
    clipped = [_normalize_row(r, len(cols)) for r in rows[:MAX_CHART_POINTS]]
    cat_idx, series_idxs = _pick_chart_axes(cols, clipped)
    if cat_idx is not None:
        categories = [str(r[cat_idx]) if r[cat_idx] is not None else "—" for r in clipped]
        temporal = any(_is_temporal_value(r[cat_idx]) for r in clipped)
        x_label = cols[cat_idx][:80]
    else:
        categories = [f"Row {i + 1}" for i in range(len(clipped))]
        temporal = False
        x_label = ""
    series = [
        Series(name=cols[i][:80], values=[_to_float(r[i]) for r in clipped])
        for i in series_idxs
    ]
    y_label = cols[series_idxs[0]][:80] if len(series_idxs) == 1 else ""
    chart_input = ChartInput(
        chart_type="line" if temporal else "bar",
        categories=categories,
        series=series,
        x_label=x_label,
        y_label=y_label,
    )
    view = ChartVisualizer().build_spec(run_id, chart_input)
    return view.model_copy(update={"title": title, "source_ids": source_ids})


def _table_from_rows(
    run_id: str, title: str, cols: list[str], rows: list[list[Any]], source_ids: list[str]
) -> ViewSpec:
    normalized_rows = [_normalize_row(r, len(cols)) for r in rows[:MAX_TABLE_ROWS]]
    view = TableVisualizer().build_spec(
        run_id, TableInput(columns=[str(c) for c in cols], rows=normalized_rows)
    )
    return view.model_copy(update={"title": title, "source_ids": source_ids})


def _brief_from_markdown(
    run_id: str, title: str, markdown: str, doc_snippets: list[dict[str, Any]]
) -> ViewSpec:
    body = markdown.strip() or "No structured rows were returned for this query."
    source_lines: list[str] = []
    seen: set[str] = set()
    for doc in doc_snippets:
        if not isinstance(doc, dict):
            continue
        label = str(doc.get("title") or doc.get("doc_id") or doc.get("id") or "").strip()
        uri = str(doc.get("source_uri") or doc.get("url") or "").strip()
        if not label and not uri:
            continue
        entry = f"- {label} ({uri})" if label and uri else f"- {label or uri}"
        if entry not in seen:
            seen.add(entry)
            source_lines.append(entry)
    if source_lines:
        suffix = "\n\n### Sources\n" + "\n".join(source_lines)
        if len(body) + len(suffix) <= MAX_BRIEF_CHARS:
            body = body + suffix
        elif len(body) >= MAX_BRIEF_CHARS:
            body = body[:MAX_BRIEF_CHARS]
    else:
        body = body[:MAX_BRIEF_CHARS]
    source_ids = _source_ids_from_docs(doc_snippets)
    view = BriefVisualizer().build_spec(
        run_id, BriefInput(markdown=body[:MAX_BRIEF_CHARS], citations=source_ids)
    )
    return view.model_copy(update={"title": title, "source_ids": source_ids})


def derive_safe_title(
    sql_results: list[dict[str, Any]], doc_snippets: list[dict[str, Any]]
) -> str:
    """Build a schema/source-derived title without copying raw user prompts or row values."""
    last = _last_non_empty_sql(sql_results)
    if last is not None:
        cols = [str(c) for c in last.get("columns", [])]
        rows = last.get("rows", [])
        if len(rows) == 1 and 1 <= len(cols) <= 4:
            preview = ", ".join(_human_label(c) for c in cols[:2])
            return redact_text(f"Key metrics ({preview})", 80)
        if len(rows) >= 2 and _has_numeric_column(cols, rows):
            cat_idx, series_idxs = _pick_chart_axes(cols, rows)
            metric = _human_label(cols[series_idxs[0]])
            if cat_idx is not None:
                return redact_text(f"{metric} by {_human_label(cols[cat_idx])}", 80)
            return redact_text(f"{metric} overview", 80)
        return "Query results table"
    if doc_snippets:
        count = len(doc_snippets)
        return f"Research brief ({count} source{'s' if count != 1 else ''})"
    return "Research brief"


def extract_tool_outputs(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Rebuild structured SQL results and document snippets from persisted messages."""
    sql_results: list[dict[str, Any]] = []
    doc_snippets: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        raw = msg.get("content")
        if role == "system" and isinstance(raw, str) and raw.startswith(PLAN_HEADER):
            if "```json\n" in raw:
                try:
                    plan = json.loads(raw.split("```json\n", 1)[1].rsplit("\n```", 1)[0])
                except json.JSONDecodeError:
                    plan = {}
                organized = plan.get("organized_web_evidence") if isinstance(plan, dict) else None
                if isinstance(organized, dict) and isinstance(organized.get("documents"), list):
                    doc_snippets.extend(
                        d for d in organized["documents"] if isinstance(d, dict)
                    )
            continue
        if role != "tool" or not isinstance(raw, str) or not raw.startswith("{"):
            continue
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(body, dict) or not body.get("ok"):
            continue
        tool = body.get("tool")
        data = body.get("data")
        if not isinstance(data, dict):
            continue
        if tool == "duckdb_sql" and isinstance(data.get("columns"), list) and isinstance(data.get("rows"), list):
            sql_results.append({**data, "source_ids": list(body.get("citations") or [])})
        elif tool == "doc_search" and isinstance(data.get("hits"), list):
            doc_snippets.extend(h for h in data["hits"] if isinstance(h, dict))
        elif tool == "web_fetch" and data.get("doc_id"):
            doc_snippets.append(
                {
                    "doc_id": data["doc_id"],
                    "title": data.get("title", ""),
                    "source_uri": data.get("url", ""),
                    "snippet": str(data.get("excerpt") or "")[:300],
                }
            )
    return sql_results, doc_snippets


def ensure_mandatory_view(
    *,
    existing_views: list[ViewSpec],
    sql_results: list[dict[str, Any]],
    doc_snippets: list[dict[str, Any]],
    answer_markdown: str,
    query: str,
    run_id: str = "adhoc",
    title_override: str | None = None,
) -> list[ViewSpec]:
    """Guarantee every completed run returns at least one validated `ViewSpec`."""
    if existing_views:
        return existing_views

    title = title_override or redact_text(query, 100) or "Research summary"
    last = _last_non_empty_sql(sql_results)
    if last is not None:
        cols = [str(c) for c in last.get("columns", [])]
        rows = last.get("rows", [])
        source_ids = _source_ids_from_sql(last)
        if len(rows) == 1 and 1 <= len(cols) <= 4:
            return [_kpi_from_row(run_id, title, cols, rows[0], source_ids)]
        if len(rows) >= 2 and _has_numeric_column(cols, rows):
            return [_chart_from_rows(run_id, title, cols, rows, source_ids)]
        return [_table_from_rows(run_id, title, cols, rows, source_ids)]

    return [_brief_from_markdown(run_id, title, answer_markdown, doc_snippets)]
