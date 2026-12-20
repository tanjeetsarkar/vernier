"""M8: provenance is harvested from real tool results, never from the model's own claims."""

from __future__ import annotations

from omni_bi.harness.provenance import ProvenanceCollector
from omni_bi.plugins.protocols import ToolResult
from omni_bi.plugins.tools.doc_search import DocSearchInput, DocSearchTool
from omni_bi.plugins.tools.duckdb_sql import DuckdbSqlInput, DuckdbSqlTool
from omni_bi.plugins.tools.web_fetch import WebFetchInput, WebFetchTool
from omni_bi.services import Services

SQL = (
    "SELECT region, SUM(revenue) AS revenue FROM sample_sales "
    "WHERE region <> 'West' GROUP BY region ORDER BY region"
)


async def test_captures_exact_sql_rows_and_verbatim_passages(seeded: Services) -> None:
    ctx = seeded.context("run_test")
    collector = ProvenanceCollector(seeded.store)
    sql_params = DuckdbSqlInput(sql=SQL)
    await collector.observe(
        "duckdb_sql", sql_params, await DuckdbSqlTool().execute(ctx, sql_params)
    )
    search_params = DocSearchInput(query="port strike")
    search = await DocSearchTool().execute(ctx, search_params)
    await collector.observe("doc_search", search_params, search)

    ds = (await seeded.store.list_datasets())[0]
    doc_id = search.citations[0]
    prov = await collector.finalize([doc_id, ds.id], unverified=[])

    assert prov.sql_queries == [SQL]
    assert prov.filters_applied == ["region <> 'West'"]
    assert prov.rows_analyzed == 3 and prov.total_rows == 96 and not prov.sampled
    assert [(p.citation_index, p.source_id) for p in prov.passages] == [(1, doc_id), (2, ds.id)]
    doc = await seeded.store.get_document(doc_id)
    assert doc is not None
    words = " ".join(doc.content_md.split())
    parts = [p.strip() for p in prov.passages[0].excerpt.split("…") if p.strip()]
    assert parts and all(p in words for p in parts)
    assert not prov.passages[0].excerpt.startswith("#")
    assert prov.passages[1].excerpt.splitlines()[:2] == ["region | revenue", "Midwest | 1090320.0"]
    assert set(prov.data_freshness) == {ds.id, doc_id}
    assert prov.uncertainty_flags == []


async def test_truncated_results_mark_partial_coverage(seeded: Services) -> None:
    ctx = seeded.context("run_test")
    ctx.settings = ctx.settings.model_copy(update={"sql_row_limit": 5})
    params = DuckdbSqlInput(sql="SELECT * FROM sample_sales")
    collector = ProvenanceCollector(seeded.store)
    await collector.observe("duckdb_sql", params, await DuckdbSqlTool().execute(ctx, params))
    prov = await collector.finalize([], unverified=[])
    assert prov.sampled and prov.rows_analyzed == 5
    assert prov.uncertainty_flags == ["partial_coverage"]


async def test_blocked_fetch_and_empty_search_raise_flags(seeded: Services) -> None:
    ctx = seeded.context("run_test")
    ctx.web_enabled = True
    url = "https://news.example.com/missing"
    ctx.observed_urls.add(url)
    collector = ProvenanceCollector(seeded.store)
    fetch_params = WebFetchInput(url=url)
    fetched = await WebFetchTool().execute(ctx, fetch_params)
    assert not fetched.ok
    await collector.observe("web_fetch", fetch_params, fetched)
    await collector.observe("doc_search", None, ToolResult(ok=True, data={"hits": []}))
    prov = await collector.finalize([], unverified=["doc_" + "0" * 32])
    assert prov.uncertainty_flags == ["source_blocked", "low_confidence", "unverified_claim"]
    assert prov.passages == []


async def test_answer_cannot_cite_a_passage_no_tool_returned(seeded: Services) -> None:
    collector = ProvenanceCollector(seeded.store)
    ds = (await seeded.store.list_datasets())[0]
    prov = await collector.finalize([ds.id], unverified=[])
    assert prov.passages == []


async def test_raw_state_round_trips_across_an_approval_pause(seeded: Services) -> None:
    ctx = seeded.context("run_test")
    first = ProvenanceCollector(seeded.store)
    params = DuckdbSqlInput(sql=SQL)
    await first.observe("duckdb_sql", params, await DuckdbSqlTool().execute(ctx, params))
    resumed = ProvenanceCollector(seeded.store, first.raw())
    ds = (await seeded.store.list_datasets())[0]
    prov = await resumed.finalize([ds.id], unverified=[])
    assert prov.sql_queries == [SQL] and prov.passages[0].source_id == ds.id
