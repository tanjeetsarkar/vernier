"""Tests for v1.1 `ResearchPlanner`: local-first audit, parallel facets, SSE events, comparison table."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import httpx

from omni_bi.harness.events import EventBus
from omni_bi.harness.research_planner import ResearchPlanner, extract_subject, facet_slug
from omni_bi.knowledge import make_document
from omni_bi.models import Run, WorkspaceSettings, utcnow
from omni_bi.net.search import SearchResult
from omni_bi.services import Services
from tests.helpers import Route


def _make_html_table_page(title: str, rows: list[tuple[str, str, str]]) -> bytes:
    trs = "".join(
        f"<tr><td>{name}</td><td>{tier}</td><td>{price}</td></tr>"
        for name, tier, price in rows
    )
    return (
        f"<html><head><title>{title}</title></head><body><article>"
        f"<h1>{title}</h1>"
        "<p>Independent comparison table covering core pricing and tier metrics for each tool.</p>"
        "<table><tr><th>Platform</th><th>Tier</th><th>Monthly USD</th></tr>"
        f"{trs}</table></article></body></html>"
    ).encode()


async def _create_run(services: Services, run_id: str, prompt: str) -> str:
    thread = await services.store.create_thread("Research Thread")
    now = utcnow()
    await services.store.create_run(
        Run(
            id=run_id,
            thread_id=thread.id,
            project_id=thread.project_id,
            prompt=prompt,
            created_at=now,
            updated_at=now,
        )
    )
    return run_id


class _TrackingSearchProvider:
    name = "tracking"

    def __init__(
        self,
        url_map: dict[str, list[SearchResult]],
        *,
        delay_s: float = 0.03,
        fail_substring: str | None = None,
    ) -> None:
        self.url_map = url_map
        self.delay_s = delay_s
        self.fail_substring = fail_substring
        self.queries: list[str] = []
        self.active = 0
        self.max_active = 0

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        self.queries.append(query)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.delay_s)
            if self.fail_substring and self.fail_substring in query.lower():
                raise httpx.ConnectError("simulated search outage")
            for key, results in self.url_map.items():
                if key in query.lower():
                    return results[:max_results]
            return []
        finally:
            self.active -= 1


def test_extract_subject_strips_framing() -> None:
    assert extract_subject("Research Supabase database platform?") == "Supabase database platform"
    assert extract_subject("Compare Stripe and its competitors") == "Stripe"
    assert extract_subject("What is Metformin 500mg?") == "Metformin 500mg"


async def test_local_first_skips_fresh_covered_facets_and_fetches_stale(
    services: Services,
) -> None:
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    competitors_facet_id = facet_slug("Similar Software & Competitors")
    overview_facet_id = facet_slug("Overview & Core Capabilities")
    now = utcnow()
    stale = now - timedelta(days=45)

    # 2 fresh docs tagged for Competitors facet -> covered_locally.
    for idx in (1, 2):
        doc = make_document(
            source_plugin="web_organizer",
            source_uri=f"https://example.org/comp-{idx}",
            title=f"Supabase competitor comparison {idx}",
            content_md=f"Supabase competes with Neon and PlanetScale ({idx}).",
            metadata={"facet_id": competitors_facet_id, "subject": "Supabase database"},
        ).model_copy(update={"ingested_at": now})
        await services.store.add_document(doc)

    # 2 STALE docs for Overview facet -> must NOT count as fresh coverage.
    for idx in (1, 2):
        doc = make_document(
            source_plugin="web_organizer",
            source_uri=f"https://example.org/stale-{idx}",
            title=f"Old Supabase overview {idx}",
            content_md=f"Outdated overview notes for Supabase ({idx}).",
            metadata={"facet_id": overview_facet_id, "subject": "Supabase database"},
        ).model_copy(update={"ingested_at": stale})
        await services.store.add_document(doc)

    bus = EventBus(services.store)
    run_id = await _create_run(services, "run_local_first", "Research Supabase database")
    ctx = services.context(run_id, web=await services.web_policy())
    planner = ResearchPlanner(bus=bus, max_age_days=30, min_local_sources=2)

    plan = await planner.plan(
        "Research Supabase database",
        ctx,
        covered_facets=["Pricing & Ecosystem Integrations"],
    )
    by_id = {f.facet_id: f for f in plan.facets}
    assert plan.pack_id == "software_tech"
    assert 4 <= len(plan.facets) <= 6
    assert by_id[competitors_facet_id].status == "covered_locally"
    assert len(by_id[competitors_facet_id].local_source_ids) == 2
    assert by_id[facet_slug("Pricing & Ecosystem Integrations")].status == "covered_locally"
    assert by_id[overview_facet_id].status == "pending"

    events = await services.store.list_events(run_id)
    assert len(events) == 1
    assert events[0].event_type == "research_plan_ready"
    assert events[0].payload["pack_id"] == "software_tech"
    assert events[0].payload["subject"] == "Supabase database"
    assert len(events[0].payload["facets"]) == len(plan.facets)


async def test_parallel_execution_bounded_concurrency_tags_and_compare_table(
    services: Services, fetch_routes: dict[str, Route]
) -> None:
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    shared_url = "https://public.example.org/supabase-shared"
    bench_url = "https://public.example.org/supabase-benchmarks"
    reviews_url = "https://public.example.org/supabase-reviews"
    blocked_url = "https://news.example.com/supabase-paywall"

    fetch_routes[shared_url] = (
        200,
        {"content-type": "text/html"},
        _make_html_table_page(
            "Supabase Pricing Comparison",
            [("Supabase", "Pro", "25"), ("Neon", "Launch", "19")],
        ),
    )
    fetch_routes[bench_url] = (
        200,
        {"content-type": "text/html"},
        _make_html_table_page(
            "Database Benchmarks",
            [("PlanetScale", "Scaler", "39")],
        ),
    )
    fetch_routes[reviews_url] = (
        200,
        {"content-type": "text/html"},
        (
            b"<html><head><title>Developer Reviews</title></head><body><article>"
            b"<h1>Developer Reviews</h1>"
            b"<p>Developers praise Supabase Postgres workflows and fast setup while noting cold-start tradeoffs.</p>"
            b"</article></body></html>"
        ),
    )
    fetch_routes[blocked_url] = (402, {"content-type": "text/html"}, b"<title>Paywall</title>")

    provider = _TrackingSearchProvider(
        {
            "overview": [SearchResult(title="Overview", url=shared_url)],
            "benchmarks": [
                SearchResult(title="Benchmarks", url=bench_url),
                SearchResult(title="Dup", url=shared_url),
            ],
            "competitors": [SearchResult(title="Paywall", url=blocked_url)],
            "reviews": [SearchResult(title="Reviews", url=reviews_url)],
            "pricing": [SearchResult(title="Shared", url=shared_url)],
        },
        delay_s=0.04,
    )
    bus = EventBus(services.store)
    run_id = await _create_run(services, "run_parallel_m6", "Analyze Supabase database")
    ctx = services.context(run_id, web=await services.web_policy())
    ctx.search = provider
    ctx.search_providers = (provider,)

    planner = ResearchPlanner(bus=bus, max_concurrency=3, max_urls_per_facet=2)
    result = await planner.plan_and_execute("Analyze Supabase database", ctx)

    # All 5 facets searched, but semaphore capped concurrent searches at <= 3.
    assert len(provider.queries) == 5
    assert provider.max_active <= 3
    assert provider.max_active >= 2

    # Event order: research_plan_ready first, followed by one facet_completed per facet.
    events = await services.store.list_events(run_id)
    assert events[0].event_type == "research_plan_ready"
    completed_events = [e for e in events if e.event_type == "facet_completed"]
    assert len(completed_events) == 5
    statuses_by_facet = {e.payload["facet_id"]: e.payload["status"] for e in completed_events}
    assert statuses_by_facet[facet_slug("Similar Software & Competitors")] == "blocked"
    assert statuses_by_facet[facet_slug("Overview & Core Capabilities")] == "completed"

    # URL deduplication: shared_url only fetched/stored once across facets.
    uris = [d.source_uri for d in result.documents]
    assert uris.count(shared_url) == 1
    assert len(result.documents) == 3

    # Every Silver doc carries facet_id and points to an existing immutable Bronze blob.
    for doc in result.documents:
        assert doc.metadata.get("facet_id")
        raw_blob = doc.metadata.get("raw_blob")
        assert isinstance(raw_blob, str) and services.blobs.exists(raw_blob)

    # Blocked source persisted separately, never indexed.
    blocked = await services.store.list_blocked_sources(ctx.project_id)
    assert len(blocked) == 1

    # Unified comparison table promoted to immutable Silver Parquet & queryable in DuckDB.
    comp = result.comparison_table
    assert comp is not None
    assert comp.table_name == "research_compare_run_parallel_m6"
    assert comp.row_count == 3
    assert await asyncio.to_thread(Path(comp.silver_snapshot_path).is_file)

    sql_res = await ctx.analytics.execute_readonly_sql(
        f'SELECT platform, monthly_usd FROM "{comp.table_name}" ORDER BY monthly_usd ASC'
    )
    assert sql_res.row_count == 3
    assert sql_res.rows[0] == ["Neon", 19]


async def test_web_disabled_skips_all_pending_and_failure_isolation(
    services: Services, fetch_routes: dict[str, Route]
) -> None:
    # 1. Web disabled -> zero searches, all pending facets marked skipped.
    bus = EventBus(services.store)
    run_id = await _create_run(services, "run_disabled_m6", "Research Stripe company revenue")
    ctx = services.context(run_id, web=await services.web_policy())
    planner = ResearchPlanner(bus=bus)
    skipped_res = await planner.plan_and_execute("Research Stripe company revenue", ctx)
    assert skipped_res.plan.pack_id == "finance_market"
    assert all(f.status == "skipped" for f in skipped_res.plan.facets)
    events = await services.store.list_events(run_id)
    assert [e.event_type for e in events].count("facet_completed") == len(skipped_res.plan.facets)

    # 2. Single-facet search error does not cancel sibling facets.
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    ok_url = "https://public.example.org/stripe-overview"
    fetch_routes[ok_url] = (
        200,
        {"content-type": "text/html"},
        (
            b"<html><head><title>Stripe Overview</title></head><body><article>"
            b"<h1>Stripe Overview</h1>"
            b"<p>Stripe provides payment processing infrastructure and developer billing tools globally.</p>"
            b"</article></body></html>"
        ),
    )
    provider = _TrackingSearchProvider(
        {"overview": [SearchResult(title="Stripe Overview", url=ok_url)]},
        delay_s=0.01,
        fail_substring="reviews",
    )
    run_id2 = await _create_run(services, "run_partial_fail_m6", "Research Stripe company")
    ctx2 = services.context(run_id2, web=await services.web_policy())
    ctx2.search = provider
    ctx2.search_providers = (provider,)

    res2 = await planner.plan_and_execute("Research Stripe company", ctx2)
    by_facet = {o.facet_id: o for o in res2.outcomes}
    assert by_facet[facet_slug("Recent News & Analyst Sentiment")].status == "failed"
    assert by_facet[facet_slug("Business Model & Overview")].status == "completed"
    assert len(res2.documents) == 1
