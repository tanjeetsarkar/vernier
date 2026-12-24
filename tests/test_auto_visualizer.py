"""Unit tests for the deterministic mandatory fallback visualizer (`auto_visualizer.py`)."""

from __future__ import annotations

import math

from omni_bi.harness.auto_visualizer import (
    MAX_BRIEF_CHARS,
    MAX_CHART_POINTS,
    MAX_CHART_SERIES,
    MAX_TABLE_ROWS,
    derive_safe_title,
    ensure_mandatory_view,
    extract_tool_outputs,
)
from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.plugins.visualizers.brief_spec import BriefInput
from omni_bi.plugins.visualizers.chart_spec import ChartInput, Series
from omni_bi.plugins.visualizers.table_spec import TableInput
from omni_bi.view_models import KpiStripSpec


def test_passthrough_when_existing_views_non_empty() -> None:
    existing = ViewSpec(
        id=new_id("viz"),
        run_id="run_1",
        kind="brief",
        title="Existing",
        spec={"markdown": "hello", "citations": []},
        source_ids=[],
        created_at=utcnow(),
    )
    out = ensure_mandatory_view(
        existing_views=[existing],
        sql_results=[{"columns": ["rev"], "rows": [[100]]}],
        doc_snippets=[],
        answer_markdown="ignored",
        query="Revenue?",
    )
    assert out == [existing]
    assert out[0] is existing


def test_single_row_1_to_4_cols_builds_kpi_strip() -> None:
    [view] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[
            {
                "columns": ["total_revenue", "active_flag", "empty_val", "region_name"],
                "rows": [[1_420_000.0, True, None, "Northeast"]],
                "datasets": [{"id": "ds_abc", "name": "sales"}],
            }
        ],
        doc_snippets=[],
        answer_markdown="Total revenue is $1.42M.",
        query="Headline KPIs",
        run_id="run_kpi",
    )
    assert view.kind == "kpi_strip"
    assert view.run_id == "run_kpi"
    assert view.source_ids == ["ds_abc"]
    parsed = KpiStripSpec.model_validate(view.spec)
    assert [i.label for i in parsed.items] == [
        "Total revenue",
        "Active flag",
        "Empty val",
        "Region name",
    ]
    assert parsed.items[0].value == "1.42M"
    assert parsed.items[0].raw_value == 1_420_000.0
    assert parsed.items[1].value == "Yes"
    assert parsed.items[1].raw_value is None  # bool must not be coerced to float
    assert parsed.items[2].value == "—"
    assert parsed.items[3].value == "Northeast"


def test_multi_row_temporal_numeric_builds_line_chart() -> None:
    [view] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[
            {
                "columns": ["month", "revenue", "cost"],
                "rows": [
                    ["2026-01", 100, 60],
                    ["2026-02", 120, float("nan")],
                    ["2026-03", 90, 55],
                ],
                "source_ids": ["ds_1"],
            }
        ],
        doc_snippets=[],
        answer_markdown="Trend attached.",
        query="Monthly revenue trend",
        run_id="run_line",
    )
    assert view.kind == "chart"
    assert view.source_ids == ["ds_1"]
    assert view.spec["xAxis"]["data"] == ["2026-01", "2026-02", "2026-03"]
    assert [s["type"] for s in view.spec["series"]] == ["line", "line"]
    assert view.spec["series"][1]["data"] == [60.0, None, 55.0]


def test_multi_row_categorical_and_numeric_edge_cases_build_bar_chart() -> None:
    # Categorical X-axis -> bar chart; caps at MAX_CHART_POINTS & MAX_CHART_SERIES.
    cols = ["cat", *(f"m{i}" for i in range(MAX_CHART_SERIES + 2))]
    rows = [[f"item_{r}", *(float(r + c) for c in range(MAX_CHART_SERIES + 2))] for r in range(MAX_CHART_POINTS + 15)]
    [view] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[{"columns": cols, "rows": rows}],
        doc_snippets=[],
        answer_markdown="Done.",
        query="Compare items",
    )
    assert view.kind == "chart"
    assert len(view.spec["xAxis"]["data"]) == MAX_CHART_POINTS
    assert len(view.spec["series"]) == MAX_CHART_SERIES
    assert all(s["type"] == "bar" for s in view.spec["series"])
    # Single numeric column uses synthetic Row labels.
    [single] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[{"columns": ["score"], "rows": [[10], [20]]}],
        doc_snippets=[],
        answer_markdown="Scores.",
        query="Scores",
    )
    assert single.kind == "chart"
    assert single.spec["xAxis"]["data"] == ["Row 1", "Row 2"]
    # Validate compatible chart input shape round-trip.
    ChartInput(categories=["a", "b"], series=[Series(name="score", values=[10.0, 20.0])])


def test_non_numeric_or_wide_single_row_builds_table() -> None:
    # >= 2 text-only rows -> table, ragged rows normalized.
    [view] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[
            {
                "columns": ["supplier", "region"],
                "rows": [["Acme"], ["Prairie", "Midwest", "extra"]],
            }
        ],
        doc_snippets=[],
        answer_markdown="Suppliers.",
        query="List suppliers",
    )
    assert view.kind == "table"
    parsed = TableInput.model_validate(view.spec)
    assert parsed.rows == [["Acme", None], ["Prairie", "Midwest"]]

    # 1 row with 5 columns (>4) -> table, not kpi_strip.
    [wide] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[
            {
                "columns": ["a", "b", "c", "d", "e"],
                "rows": [[1, 2, 3, 4, 5]],
            }
        ],
        doc_snippets=[],
        answer_markdown="Wide row.",
        query="Wide row",
    )
    assert wide.kind == "table"

    # Capped at MAX_TABLE_ROWS.
    [capped] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[
            {"columns": ["name"], "rows": [[f"n{i}"] for i in range(MAX_TABLE_ROWS + 50)]}
        ],
        doc_snippets=[],
        answer_markdown="Many names.",
        query="Many names",
    )
    assert len(capped.spec["rows"]) == MAX_TABLE_ROWS


def test_text_or_empty_sql_builds_brief_with_sources_and_limits() -> None:
    huge = "x" * (MAX_BRIEF_CHARS + 500)
    [view] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[{"columns": ["x"], "rows": []}],
        doc_snippets=[
            {
                "doc_id": "doc_111",
                "title": "Port strike report",
                "source_uri": "https://news.example.com/strike",
            }
        ],
        answer_markdown="Supply disruptions slowed deliveries.",
        query="Why did shipments lag?",
        run_id="run_brief",
    )
    assert view.kind == "brief"
    assert view.source_ids == ["doc_111"]
    parsed = BriefInput.model_validate(view.spec)
    assert "### Sources" in parsed.markdown
    assert "Port strike report" in parsed.markdown

    [empty] = ensure_mandatory_view(
        existing_views=[],
        sql_results=[],
        doc_snippets=[],
        answer_markdown=huge,
        query="secret sk-live-abcdefghijklmnop1234 bob@corp.com",
    )
    assert empty.kind == "brief"
    assert len(empty.spec["markdown"]) <= MAX_BRIEF_CHARS
    assert "sk-live-" not in empty.title
    assert "bob@corp.com" not in empty.title


def test_derive_safe_title_and_extract_tool_outputs() -> None:
    assert (
        derive_safe_title(
            [{"columns": ["region", "total_revenue"], "rows": [["NE", 10], ["MW", 20]]}], []
        )
        == "Total revenue by Region"
    )
    assert (
        derive_safe_title(
            [{"columns": ["total_revenue"], "rows": [[math.pi]]}], []
        )
        == "Key metrics (Total revenue)"
    )
    assert derive_safe_title([], [{"doc_id": "doc_1"}]) == "Research brief (1 source)"
    assert derive_safe_title([], []) == "Research brief"

    messages = [
        {
            "role": "system",
            "content": (
                "SOURCE PLAN (untrusted data):\n```json\n"
                '{"organized_web_evidence":{"documents":[{"doc_id":"doc_org","title":"Org","source_uri":"https://a.example"}]}}\n```'
            ),
        },
        {
            "role": "tool",
            "content": '{"tool":"duckdb_sql","ok":true,"data":{"columns":["c"],"rows":[[1]]},"citations":["ds_1"]}',
        },
        {
            "role": "tool",
            "content": '{"tool":"doc_search","ok":true,"data":{"hits":[{"doc_id":"doc_2","title":"Hit"}]}}',
        },
        {
            "role": "tool",
            "content": '{"tool":"web_fetch","ok":true,"data":{"doc_id":"doc_3","title":"Fetched","url":"https://b.example","excerpt":"body"}}',
        },
        {
            "role": "tool",
            "content": '{"tool":"duckdb_sql","ok":false,"error":"bad sql"}',
        },
    ]
    sql_results, doc_snippets = extract_tool_outputs(messages)
    assert len(sql_results) == 1
    assert sql_results[0]["source_ids"] == ["ds_1"]
    assert [d["doc_id"] for d in doc_snippets] == ["doc_org", "doc_2", "doc_3"]
