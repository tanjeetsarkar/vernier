"""Ingestors and research tools against offline fixtures (M2 acceptance)."""

from __future__ import annotations

from typing import Any

from omni_bi.net.search import SearchResult
from omni_bi.plugins.protocols import PluginContext, ToolResult
from omni_bi.services import Services, WebPolicy
from tests.conftest import FIXTURES
from tests.helpers import FakeSearch, Route, html_page


async def call(svc: Services, ctx: PluginContext, tool: str, params: dict[str, Any]) -> ToolResult:
    plugin = svc.registry.get_callable(tool)
    assert plugin is not None
    return await plugin.execute(ctx, plugin.InputSchema.model_validate(params))


async def test_dataset_and_feed_ingest_with_dedup(services: Services) -> None:
    first = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    assert first.datasets[0].name == "sample_sales" and first.datasets[0].row_count == 96
    again = await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    assert again.skipped_duplicates == 1 and again.datasets[0].id == first.datasets[0].id
    feed = await services.ingest("rss_news", {"path": str(FIXTURES / "sample_news.xml")})
    assert len(feed.documents) == 4
    assert all(d.content_hash and d.ingested_at and d.source_uri for d in feed.documents)
    assert (
        await services.ingest("rss_news", {"path": str(FIXTURES / "sample_news.xml")})
    ).skipped_duplicates == 4


async def test_sql_tool_returns_measured_rows_and_cites_dataset(seeded: Services) -> None:
    ctx = seeded.context("run_x")
    result = await call(
        seeded,
        ctx,
        "duckdb_sql",
        {
            "sql": "SELECT region, SUM(revenue) AS rev FROM sample_sales GROUP BY region ORDER BY region",
        },
    )
    assert result.ok and len(result.data["rows"]) == 4
    ds = await seeded.store.get_dataset_by_name("sample_sales")
    assert ds is not None and result.citations == [ds.id]
    rejected = await call(seeded, ctx, "duckdb_sql", {"sql": "DROP TABLE sample_sales"})
    assert not rejected.ok and "rejected" in (rejected.error or "")


async def test_doc_search_finds_cited_news(seeded: Services) -> None:
    result = await call(
        seeded, seeded.context(), "doc_search", {"query": "Acme port strike delays"}
    )
    assert result.ok and result.citations
    assert any("strike" in h["title"].lower() for h in result.data["hits"])


async def test_create_view_and_decision_reject_unobserved_ids(seeded: Services) -> None:
    ctx = seeded.context("run_x")
    view = await call(
        seeded,
        ctx,
        "create_view",
        {
            "kind": "table",
            "title": "t",
            "params": {"columns": ["a"], "rows": [[1]]},
            "source_ids": ["ds_" + "0" * 32],
        },
    )
    assert not view.ok and "not observed" in (view.error or "")
    decision = await call(
        seeded,
        ctx,
        "record_decision",
        {
            "title": "d",
            "recommendation": "r",
            "rationale": "x",
            "confidence": "low",
            "evidence_ids": ["doc_" + "0" * 32],
        },
    )
    assert not decision.ok and "not observed" in (decision.error or "")


async def test_web_tools_skip_without_opt_in_and_send_nothing(
    services: Services, fake_search: FakeSearch
) -> None:
    policy = await services.web_policy()
    assert not policy.search_effective and policy.reason
    ctx = services.context("run_x", web=policy)
    search = await call(services, ctx, "web_search", {"query": "acme logistics strike"})
    fetch = await call(services, ctx, "web_fetch", {"url": "https://news.example.com/a"})
    assert search.skipped and fetch.skipped and fake_search.queries == []


async def test_web_search_minimizes_and_fetch_requires_observed_url(
    services: Services, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> None:
    url = "https://news.example.com/acme-strike"
    fake_search._results = [SearchResult(title="Acme strike", url=url, snippet="Port strike")]
    fetch_routes[url] = (
        200,
        {"content-type": "text/html"},
        html_page("Acme strike hits ports", "Dock workers walked out.\n\nDelays expected."),
    )
    ctx = services.context("run_x", web=WebPolicy(True, True))
    ctx.private_terms = {"sample_sales"}
    refused = await call(services, ctx, "web_fetch", {"url": url})
    assert not refused.ok and "not observed" in (refused.error or "")
    found = await call(services, ctx, "web_search", {"query": "sample_sales acme strike news"})
    assert fake_search.queries == ["acme strike news"] and found.leads == [url]
    ctx.observed_urls.update(found.leads)
    fetched = await call(services, ctx, "web_fetch", {"url": url})
    assert fetched.ok and fetched.citations[0].startswith("doc_")
    doc = await services.store.get_document(fetched.citations[0])
    assert doc is not None and doc.source_uri == url and doc.content_hash


async def test_web_fetch_blocks_private_destinations(services: Services) -> None:
    ctx = services.context("run_x", web=WebPolicy(True, True))
    ctx.observed_urls.add("http://169.254.169.254/latest")
    result = await call(services, ctx, "web_fetch", {"url": "http://169.254.169.254/latest"})
    assert not result.ok and "blocked" in (result.error or "")
