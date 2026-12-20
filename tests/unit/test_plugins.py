"""Ingestors and research tools against offline fixtures (M2 acceptance)."""

from __future__ import annotations

from typing import Any

import pytest

from omni_bi.harness.dispatch import ToolDispatcher
from omni_bi.harness.events import EventBus
from omni_bi.models import Run, RunBudget, new_id, utcnow
from omni_bi.net.search import SearchResult
from omni_bi.plugins.protocols import PluginContext, ToolResult
from omni_bi.plugins.tools.record_decision import record_decision_source_yield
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


async def test_actual_web_outcomes_and_persisted_decision_yield(
    services: Services, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> None:
    link = "https://news.example.com/public-path?token=not-a-real-secret"
    blocked = "https://news.example.com/subscribers-only"
    fake_search._results = [SearchResult(title="Report", url=link)]
    fetch_routes[link] = (200, {"content-type": "text/plain"}, b"The public archive is open.")
    fetch_routes[blocked] = (402, {}, b"Subscription required")
    thread = await services.store.create_thread("Research")
    run = Run(
        id=new_id("run"),
        thread_id=thread.id,
        prompt="public archive open",
        budget=RunBudget(),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    await services.store.create_run(run)
    ctx = services.context(run.id, web=WebPolicy(True, True))
    assert not (await call(services, ctx, "web_fetch", {"url": link})).ok
    assert await services.store.list_source_telemetry(ctx.project_id) == []
    search = await call(services, ctx, "web_search", {"query": run.prompt})
    ctx.observed_urls.update([*search.leads, blocked])
    fetched = await call(services, ctx, "web_fetch", {"url": link})
    assert fetched.ok
    assert (await call(services, ctx, "web_fetch", {"url": blocked})).data["blocked_source_id"]
    ctx.observed_ids.update(fetched.citations)
    result = await call(
        services,
        ctx,
        "record_decision",
        {
            "title": "Open archive",
            "recommendation": "Use it",
            "rationale": "The archive reports that it is open",
            "confidence": "high",
            "evidence_ids": fetched.citations * 2,
        },
    )
    assert result.decision is not None
    await record_decision_source_yield(ctx, result.decision)
    assert all(
        source.cited_in_decisions == 0
        for source in await services.store.list_source_telemetry(ctx.project_id)
    )

    dispatcher = ToolDispatcher(
        services.registry, services.store, EventBus(services.store), ctx, timeout_seconds=5
    )
    await dispatcher.absorb(result, {"content": ""})
    await record_decision_source_yield(ctx, result.decision)
    sources = {
        item.source_key: item for item in await services.store.list_source_telemetry(ctx.project_id)
    }
    provider, domain = sources["provider:fake"], sources["domain:news.example.com"]
    assert (domain.total_calls, domain.success_calls, domain.blocked_calls) == (2, 1, 1)
    assert domain.cited_in_decisions == provider.cited_in_decisions == 1
    assert domain.reliability_score == pytest.approx(0.5)
    assert provider.reliability_score == pytest.approx(1)
    assert "not-a-real-secret" not in domain.model_dump_json()
    assert "public-path" not in domain.model_dump_json()
