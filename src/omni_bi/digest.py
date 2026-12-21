"""Instant auto-digest builders: deterministic summaries, a KPI headline view, starter questions.

The dataset path reads only the stored profile plus a few aggregate read-only queries, so it
is instant and works offline. Orchestration (and the optional LLM polish) lives in `starters.py`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from omni_bi.models import (
    Dataset,
    Document,
    SourceDigest,
    StarterQuestion,
    ViewSpec,
    new_id,
    utcnow,
)
from omni_bi.store.base import AnalyticsStore
from omni_bi.view_models import KpiItem, KpiStripSpec

log = logging.getLogger(__name__)

_NUMERIC = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "DOUBLE", "FLOAT", "REAL")
_METRIC_HINTS = (
    "revenue",
    "sales",
    "amount",
    "profit",
    "margin",
    "cost",
    "price",
    "spend",
    "value",
    "total",
    "units",
    "quantity",
    "qty",
    "count",
)
_CATEGORY_HINTS = (
    "region",
    "category",
    "segment",
    "country",
    "state",
    "city",
    "product",
    "channel",
    "department",
    "type",
    "supplier",
)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def fmt_number(value: float) -> str:
    """Compact human number: 4850000 -> 4.85M, 1234.5 -> 1.23K, 12.345 -> 12.35."""
    magnitude = abs(value)
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if magnitude >= size:
            return f"{value / size:.2f}".rstrip("0").rstrip(".") + suffix
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _is_numeric(dtype: str) -> bool:
    upper = dtype.upper()
    unsigned = upper.startswith("U") and upper[1:] in _NUMERIC
    return upper in _NUMERIC or unsigned or upper.startswith(("DECIMAL", "NUMERIC"))


def _is_identifier(name: str) -> bool:
    lower = name.lower()
    return lower == "id" or lower.endswith("_id") or lower in {"year", "zip", "postal_code"}


@dataclass(frozen=True)
class DatasetShape:
    """The columns a digest talks about, chosen from the stored profile only."""

    date_col: str | None
    metric_col: str | None
    category_col: str | None


def dataset_shape(ds: Dataset) -> DatasetShape:
    dates = [c.name for c in ds.columns if c.dtype.upper().startswith(("DATE", "TIMESTAMP"))]
    numeric = [c.name for c in ds.columns if _is_numeric(c.dtype) and not _is_identifier(c.name)]
    metric = next(
        (n for hint in _METRIC_HINTS for n in numeric if hint in n.lower()),
        numeric[0] if numeric else None,
    )
    categories = [
        c for c in ds.columns if c.dtype.upper() == "VARCHAR" and 1 < c.distinct_count <= 50
    ]
    category = next(
        (c.name for hint in _CATEGORY_HINTS for c in categories if hint in c.name.lower()),
        min(categories, key=lambda c: c.distinct_count).name if categories else None,
    )
    return DatasetShape(dates[0] if dates else None, metric, category)


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


async def _scalar_rows(analytics: AnalyticsStore, sql: str) -> list[list[Any]]:
    try:
        return (await analytics.execute_readonly_sql(sql, row_limit=200, timeout_seconds=5)).rows
    except Exception as exc:  # a digest is best-effort; a failed aggregate just drops a bullet
        log.info("digest query skipped: %s", exc)
        return []


def _short_span(start: str, end: str) -> str:
    """'2024-01-01', '2024-12-01' -> 'Jan-Dec 2024'; KPI tiles are too narrow for full dates."""
    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return clip(f"{start} - {end}", 40)
    if a.year == b.year:
        return f"{a:%b}-{b:%b %Y}" if a.month != b.month else f"{b:%b %Y}"
    return f"{a:%b %Y}-{b:%b %Y}"


async def dataset_digest(analytics: AnalyticsStore, ds: Dataset) -> SourceDigest:
    shape = dataset_shape(ds)
    table = _q(ds.name)
    m, c, d = shape.metric_col, shape.category_col, shape.date_col
    bullets: list[str] = []
    kpis = [
        KpiItem(
            label="Rows",
            value=f"{ds.row_count:,}",
            raw_value=float(ds.row_count),
            meaning=f"records in {ds.name}",
        )
    ]
    span = None
    if d is not None:
        col = next(col for col in ds.columns if col.name == d)
        if col.min and col.max:
            span = f"{col.min[:10]} → {col.max[:10]}"
    bullets.append(
        f"{ds.row_count:,} rows and {len(ds.columns)} columns"
        + (f", covering {span.replace(' → ', ' to ')}." if span else ".")
    )
    if m is not None:
        rows = await _scalar_rows(analytics, f"SELECT SUM({_q(m)}), AVG({_q(m)}) FROM {table}")
        if rows and rows[0][0] is not None:
            total, avg = float(rows[0][0]), float(rows[0][1])
            bullets.append(f"Total {m} is {fmt_number(total)} (average {fmt_number(avg)} per row).")
            item = KpiItem(label=f"Total {m}"[:80], value=fmt_number(total), raw_value=total)
            if d is not None:
                series = await _scalar_rows(
                    analytics,
                    f"SELECT date_trunc('month', {_q(d)}) AS p, SUM({_q(m)}) FROM {table} "
                    f"WHERE {_q(d)} IS NOT NULL GROUP BY 1 ORDER BY 1",
                )
                spark = [float(r[1]) for r in series if r[1] is not None][-200:]
                if len(spark) >= 2 and spark[-2]:
                    change = (spark[-1] - spark[-2]) / abs(spark[-2]) * 100
                    item.delta_label = f"{change:+.1f}% vs prior month"
                    item.status = "positive" if change >= 0 else "negative"
                item.sparkline = spark
            kpis.append(item)
    if c is not None:
        measure = f"SUM({_q(m)})" if m else "COUNT(*)"
        rows = await _scalar_rows(
            analytics,
            f"SELECT {_q(c)}, {measure} FROM {table} WHERE {_q(c)} IS NOT NULL "
            "GROUP BY 1 ORDER BY 2 DESC NULLS LAST LIMIT 1",
        )
        if rows and rows[0][1] is not None:
            by = f"by {m}" if m else "by rows"
            bullets.append(f"Top {c} {by}: {rows[0][0]} ({fmt_number(float(rows[0][1]))}).")
    gaps = sorted((col for col in ds.columns if col.null_pct > 10), key=lambda x: -x.null_pct)
    bullets.append(
        "Missing values: "
        + ", ".join(f"{g.name} ({g.null_pct:.0f}% empty)" for g in gaps[:3])
        + "."
        if gaps
        else "No column is more than 10% empty."
    )
    if span:
        start, end = span.split(" → ")
        kpis.append(KpiItem(label="Date span", value=_short_span(start, end), meaning=span))
    completeness = 100 - sum(col.null_pct for col in ds.columns) / max(len(ds.columns), 1)
    kpis.append(
        KpiItem(
            label="Completeness",
            value=f"{completeness:.0f}%",
            raw_value=completeness,
            status="neutral" if completeness >= 90 else "warning",
        )
    )
    digest_id = new_id("dig")
    view = ViewSpec(
        id=new_id("viz"),
        run_id=digest_id,
        kind="kpi_strip",
        title=f"{ds.name} at a glance",
        spec=KpiStripSpec(items=kpis[:6]).model_dump(),
        source_ids=[ds.id],
        created_at=utcnow(),
    )
    headline = f"{ds.name}: {ds.row_count:,} rows"
    if len(kpis) > 1 and kpis[1].label.startswith("Total"):
        headline += f", {kpis[1].label.lower()} {kpis[1].value}"
    return SourceDigest(
        id=digest_id,
        source_id=ds.id,
        source_kind="dataset",
        headline=headline,
        bullets=bullets[:4],
        headline_view=view,
        starter_questions=dataset_questions(ds, shape),
        created_at=utcnow(),
    )


def chip(label: str, prompt: str, intent: str) -> StarterQuestion:
    return StarterQuestion.model_validate(
        {"label": clip(label, 65), "prompt": prompt, "intent_hint": intent}
    )


def dataset_questions(ds: Dataset, shape: DatasetShape) -> list[StarterQuestion]:
    m, c, d, n = shape.metric_col, shape.category_col, shape.date_col, ds.name
    by = f" by `{c}`" if c else ""
    chips: list[StarterQuestion] = []
    if d and m:
        label = f"Monthly trend of {m}" + (f" by {c}" if c else "")
        chips.append(
            chip(
                label,
                f"Show the monthly trend of `{m}`{by} in the dataset `{n}` "
                "as a line chart, and point out unusual dips or spikes.",
                "analytics",
            )
        )
    if c:
        label, measure = (
            (f"Which {c} has the highest {m}?", f"total `{m}`")
            if m
            else (f"Breakdown of rows by {c}", "number of rows")
        )
        chips.append(
            chip(
                label,
                f"Which `{c}` has the highest {measure} in `{n}`? Show a ranked table.",
                "analytics",
            )
        )
    focus = m or next((col.name for col in ds.columns if col.null_pct > 0), None)
    if focus:
        chips.append(
            chip(
                f"Check outliers and missing values in {focus}",
                f"Check `{focus}` in `{n}` for outliers and missing values, and "
                "explain how they could affect the analysis.",
                "analytics",
            )
        )
    if m:
        chips.append(
            chip(
                f"What is associated with {m}, and what next?",
                f"Using `{n}`, analyze what is associated with changes in `{m}`{by} and "
                "recommend next steps (distinguishing measured facts from hypotheses).",
                "decision",
            )
        )
    fallbacks = [
        (
            f"Summarize the {n} dataset",
            f"Summarize what the dataset `{n}` contains, with a table of its key columns.",
            "analytics",
        ),
        (f"Show a sample of {n}", f"Show the first rows of `{n}` as a table.", "analytics"),
        (
            f"What questions can {n} answer?",
            f"What business questions can the dataset `{n}` "
            "answer? Suggest three with the columns each would use.",
            "analytics",
        ),
    ]
    for label, prompt, intent in fallbacks:
        if len(chips) >= 4:
            break
        chips.append(chip(label, prompt, intent))
    return chips[:4]


def with_document_comparison(digest: SourceDigest, dataset: Dataset | None) -> SourceDigest:
    if digest.source_kind != "document" or dataset is None:
        return digest
    shape = dataset_shape(dataset)
    about = f" about `{shape.metric_col}`" if shape.metric_col else ""
    question = chip(
        f"Compare this document against {dataset.name}",
        f'Compare the document "{clip(digest.headline, 120)}" against the dataset '
        f"`{dataset.name}`: does the data{about} align with the claims it describes? "
        "Visualize it, separate measured facts from hypotheses, and cite both.",
        "hybrid",
    )
    return digest.model_copy(
        update={"starter_questions": [question, *digest.starter_questions[:3]]}
    )


def document_digest(doc: Document) -> SourceDigest:
    text = " ".join(line for line in doc.content_md.splitlines() if not line.startswith("#"))
    words = len(text.split())
    sentences = [s.strip() for s in _SENTENCE_RE.split(text) if len(s.split()) >= 6]
    when = doc.published_at.strftime("%d %b %Y") if doc.published_at else "Undated"
    bullets = [f"{when} · {words:,} words · {doc.source_uri[:80]}"]
    bullets += [clip(s, 220) for s in sentences[:2]]
    title = clip(doc.title, 120)
    chips: list[StarterQuestion] = []
    chips += [
        chip(
            "Summarize the key points of this document",
            f'Summarize the key points, dates, and claims in the document "{title}", '
            "with citations.",
            "research",
        ),
        chip(
            "Who and what does this document mention?",
            f'List the organizations, people, and places mentioned in "{title}" and how they '
            "relate, citing the document.",
            "research",
        ),
        chip(
            "What does this mean for our business?",
            f'What business risks or opportunities does the document "{title}" imply? Cite its '
            "claims, separate facts from hypotheses, and recommend next steps.",
            "decision",
        ),
    ]
    return SourceDigest(
        id=new_id("dig"),
        source_id=doc.id,
        source_kind="document",
        headline=clip(doc.title, 200),
        bullets=bullets[:4],
        starter_questions=chips[:4],
        created_at=utcnow(),
    )
