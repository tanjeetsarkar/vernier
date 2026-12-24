"""Tests for Stage 2 `WebOrganizer`: auto-search, Bronze/Silver indexing, Parquet extraction."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from omni_bi.harness.routing import RoutingPlan
from omni_bi.harness.web_organizer import WebOrganizer, extract_structured_rows
from omni_bi.models import Document, WorkspaceSettings, new_id, utcnow
from omni_bi.net.search import SearchResult
from omni_bi.services import Services
from tests.helpers import FakeSearch, Route

GPU_PAGE = (
    b"<html><head><title>Cloud GPU Hourly Pricing 2026</title></head><body><article>"
    b"<h1>Cloud GPU Hourly Pricing 2026</h1>"
    b"<p>Current cloud GPU providers publish hourly on-demand rates for H100 clusters across North America.</p>"
    b"<table><tr><th>Provider</th><th>GPU</th><th>Hourly USD</th></tr>"
    b"<tr><td>AlphaCloud</td><td>H100</td><td>2.49</td></tr>"
    b"<tr><td>BetaCompute</td><td>H100</td><td>3.10</td></tr>"
    b"<tr><td>GammaGrid</td><td>A100</td><td>1.25</td></tr>"
    b"</table></article></body></html>"
)

PROSE_ONLY_PAGE = (
    b"<html><head><title>Port Operations Update</title></head><body><article>"
    b"<h1>Port Operations Update</h1>"
    b"<p>Regional carriers reported steady turnaround times across Atlantic terminals this month "
    b"with no major labor disruptions announced by port authorities.</p>"
    b"</article></body></html>"
)

METRIC_SENTENCE_PAGE = (
    b"<html><head><title>Market Rates Brief</title></head><body><article>"
    b"<h1>Market Rates Brief</h1>"
    b"<p>Alpha Cloud costs $2.40 per hour for compute capacity. "
    b"Beta Cloud costs $3.15 per hour for equivalent hardware.</p>"
    b"</article></body></html>"
)


async def test_skips_when_sufficient_or_web_disabled(
    services: Services, fake_search: FakeSearch
) -> None:
    organizer = WebOrganizer()
    # Web disabled even when MISSING -> skipped.
    ctx = services.context("run_skip_1", web=await services.web_policy())
    plan = RoutingPlan(intents=["lookup"], candidates=[], plan_text="{}", data_coverage="MISSING")
    out = await organizer.organize(run_id="run_skip_1", prompt="Compare prices", plan=plan, ctx=ctx)
    assert out.documents == [] and out.extracted_table is None and fake_search.queries == []

    # Web enabled but SUFFICIENT -> skipped.
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    ctx2 = services.context("run_skip_2", web=await services.web_policy())
    sufficient = RoutingPlan(
        intents=["quantitative"], candidates=[], plan_text="{}", data_coverage="SUFFICIENT"
    )
    out2 = await organizer.organize(
        run_id="run_skip_2", prompt="Compare prices", plan=sufficient, ctx=ctx2
    )
    assert out2.documents == [] and out2.extracted_table is None and fake_search.queries == []


async def test_reuses_plan_leads_saves_bronze_silver_and_extracts_parquet(
    services: Services, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> None:
    url = "https://public.example.org/gpu-pricing"
    blocked_url = "https://news.example.com/paywalled-report"
    fetch_routes[url] = (200, {"content-type": "text/html"}, GPU_PAGE)
    fetch_routes[blocked_url] = (402, {"content-type": "text/html"}, b"<title>Paywall</title>")
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))

    ctx = services.context("run_gpu123", web=await services.web_policy())
    plan = RoutingPlan(
        intents=["quantitative", "external"],
        candidates=[],
        plan_text="{}",
        leads=[
            {"title": "Cloud GPU Hourly Pricing 2026", "url": url},
            {"title": "Paywalled report", "url": blocked_url},
            {"title": "Duplicate", "url": url},
        ],
        data_coverage="MISSING",
    )
    out = await WebOrganizer().organize(
        run_id="run_gpu123",
        prompt="Compare cloud GPU hourly pricing",
        plan=plan,
        ctx=ctx,
    )
    # Reused plan.leads without calling search again.
    assert fake_search.queries == []
    assert len(out.documents) == 1
    assert out.blocked_count == 1

    doc = out.documents[0]
    assert doc.id in ctx.observed_ids
    # Immutable Bronze blob persisted.
    raw_blob = doc.metadata["raw_blob"]
    assert services.blobs.exists(raw_blob)
    assert services.blobs.path_for(raw_blob).read_bytes() == GPU_PAGE
    # Silver document indexed & searchable.
    hits = await services.store.search_documents("Cloud GPU H100", limit=5)
    assert any(h.doc_id == doc.id for h in hits)
    # Blocked page recorded, never indexed.
    assert len(await services.store.list_blocked_sources(ctx.project_id)) == 1
    assert await services.store.count_documents(project_id=ctx.project_id) == 1

    # Structured table materialized into immutable Silver Parquet & queryable in DuckDB.
    ext = out.extracted_table
    assert ext is not None
    assert ext.table_name == "web_extracted_run_gpu123"
    assert ext.row_count == 3
    assert ext.dataset_id in ctx.observed_ids
    assert await asyncio.to_thread(Path(ext.silver_snapshot_path).is_file)

    ds = await services.store.get_dataset(ext.dataset_id, project_id=ctx.project_id)
    assert ds is not None and ds.metadata["web_extracted"] is True
    assert services.blobs.exists(ds.blob_hash)

    sql_res = await ctx.analytics.execute_readonly_sql(
        f'SELECT provider, hourly_usd FROM "{ext.table_name}" ORDER BY hourly_usd ASC'
    )
    assert sql_res.row_count == 3
    assert sql_res.rows[0] == ["GammaGrid", 1.25]

    payload = out.event_payload()
    assert payload["source_count"] == 1
    assert payload["blocked_count"] == 1
    assert payload["extracted_table"]["table_name"] == "web_extracted_run_gpu123"
    assert "<html>" not in json.dumps(payload)


async def test_searches_when_leads_empty_and_skips_table_for_non_quantitative(
    services: Services, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> None:
    url = "https://news.example.com/port-update"
    fake_search._results = [
        SearchResult(title="Port Operations Update", url=url, snippet="Steady ops")
    ]
    fetch_routes[url] = (200, {"content-type": "text/html"}, PROSE_ONLY_PAGE)
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))

    ctx = services.context("run_port", web=await services.web_policy())
    ctx.private_terms.add("sample_sales")
    plan = RoutingPlan(
        intents=["explanatory"], candidates=[], plan_text="{}", leads=[], data_coverage="PARTIAL"
    )
    out = await WebOrganizer().organize(
        run_id="run_port",
        prompt="Why were port operations steady on sample_sales terminals?",
        plan=plan,
        ctx=ctx,
    )
    assert len(fake_search.queries) == 1
    assert "sample_sales" not in fake_search.queries[0]
    assert len(out.documents) == 1
    assert out.extracted_table is None


async def test_metric_sentence_fallback_extracts_rows(
    services: Services, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> None:
    url = "https://public.example.org/rates-brief"
    fetch_routes[url] = (200, {"content-type": "text/html"}, METRIC_SENTENCE_PAGE)
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    ctx = services.context("run_rates", web=await services.web_policy())
    plan = RoutingPlan(
        intents=["quantitative"],
        candidates=[],
        plan_text="{}",
        leads=[{"title": "Market Rates Brief", "url": url}],
        data_coverage="MISSING",
    )
    out = await WebOrganizer().organize(
        run_id="run_rates", prompt="Compare cloud compute pricing", plan=plan, ctx=ctx
    )
    assert out.extracted_table is not None
    assert out.extracted_table.row_count >= 2
    res = await ctx.analytics.execute_readonly_sql(
        f'SELECT label, value, unit FROM "{out.extracted_table.table_name}" ORDER BY value'
    )
    assert res.rows[0][1] == 2.4


def test_extract_markdown_table_reserves_provenance_columns() -> None:
    doc = Document(
        id=new_id("doc"),
        source_plugin="web_organizer",
        source_uri="https://public.example.org/table",
        title="Comparison",
        content_md=(
            "| Option | Doc ID | Score |\n"
            "| --- | --- | --- |\n"
            "| Plan A | A1 | 95.5 |\n"
            "| Plan B | B2 | 88 |\n"
        ),
        content_hash="abc",
        ingested_at=utcnow(),
    )
    rows = extract_structured_rows([(doc, "")])
    assert len(rows) == 2
    assert rows[0]["option"] == "Plan A"
    assert rows[0]["col_doc_id"] == "A1"
    assert rows[0]["score"] == 95.5
    assert rows[0]["doc_id"] == doc.id
