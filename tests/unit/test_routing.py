"""Source routing: the harness explains where it looks for each kind of question."""

from __future__ import annotations

import httpx

from omni_bi.harness.events import EventBus
from omni_bi.harness.routing import SourceRouter, detect_intents
from omni_bi.models import RunBudget, SourceCandidate, WorkspaceSettings, new_id
from omni_bi.net.search import SearchResult
from omni_bi.plugins.tools.web_search import WebSearchInput, WebSearchTool
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.services import Services
from tests.helpers import FakeSearch


async def plan(svc: Services, prompt: str) -> tuple[dict[str, SourceCandidate], list[str], str]:
    bus = EventBus(svc.store)
    thread = await svc.store.create_thread("t")
    run_id = new_id("run")
    from omni_bi.models import Run, utcnow

    await svc.store.create_run(
        Run(
            id=run_id,
            thread_id=thread.id,
            prompt=prompt,
            budget=RunBudget(),
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    policy = await svc.web_policy()
    ctx = svc.context(run_id, web=policy)
    result = await SourceRouter(svc.registry, bus).plan(run_id, prompt, ctx, policy.reason)
    by_kind = {
        c.kind if c.kind != "dataset" else c.name: c
        for c in result.candidates
        if c.kind != "document"
    }
    summary = [e for e in await svc.store.list_events(run_id) if e.event_type == "step_completed"][
        -1
    ]
    return by_kind, result.intents, summary.payload["summary"]


def test_intents() -> None:
    assert detect_intents("Why did revenue drop?") == ["quantitative", "explanatory"]
    assert detect_intents("latest competitor prices") == ["quantitative", "external"]
    assert detect_intents("hello there") == ["lookup"]


async def test_dataset_question_selects_matching_table_by_value(seeded: Services) -> None:
    cands, _, _ = await plan(seeded, "Total units for Acme Logistics in the Northeast")
    sales = cands["sample_sales"]
    assert sales.selected and "Acme Logistics" in sales.reason and "Northeast" in sales.reason


async def test_document_question_selects_documents(seeded: Services) -> None:
    cands, _, _ = await plan(seeded, "What happened with the port strike?")
    assert cands["documents"].selected
    assert not cands["sample_sales"].selected


async def test_web_is_skipped_with_reason_when_not_opted_in(
    seeded: Services, fake_search: FakeSearch
) -> None:
    cands, _, _ = await plan(seeded, "Latest industry news on freight rates")
    assert not cands["web"].selected and "not enabled" in cands["web"].reason
    assert fake_search.queries == []


async def test_external_question_probes_web_with_minimized_query(
    seeded: Services, fake_search: FakeSearch
) -> None:
    await seeded.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    fake_search._results = [
        SearchResult(title="Freight rates climb", url="https://news.example.com/f")
    ]
    cands, intents, _ = await plan(seeded, "Latest industry news on freight rates for sample_sales")
    assert "external" in intents and cands["web"].selected and "1 lead" in cands["web"].reason
    assert fake_search.queries and "sample_sales" not in fake_search.queries[0]


async def test_mixed_question_uses_datasets_and_documents(seeded: Services) -> None:
    cands, intents, summary = await plan(seeded, "Why did Northeast revenue drop in Q3?")
    assert {"quantitative", "explanatory"} <= set(intents)
    assert cands["sample_sales"].selected and cands["documents"].selected
    assert summary.startswith("Looking in: sample_sales")


async def test_insufficient_evidence_is_reported(services: Services) -> None:
    cands, _, summary = await plan(services, "What is our churn rate in Japan?")
    assert not cands["documents"].selected and not cands["web"].selected
    assert summary.startswith("No source matched")


async def test_unrelated_question_falls_back_to_web_when_enabled(
    seeded: Services, fake_search: FakeSearch
) -> None:
    await seeded.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    cands, _, _ = await plan(seeded, "Zebra migration patterns Serengeti")
    assert cands["web"].selected and "No workspace source" in cands["web"].reason
    assert fake_search.queries == ["Zebra migration patterns Serengeti"]


class RateLimitedSearch(FakeSearch):
    name = "rate_limited"

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        self.queries.append(query)
        httpx.Response(
            429, request=httpx.Request("GET", "https://search.example.com/")
        ).raise_for_status()
        return []


async def test_provider_demotion_affects_only_automatic_consented_search(
    services: Services, fake_search: FakeSearch
) -> None:
    limited = RateLimitedSearch()
    services.search = limited
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=True))
    tool = WebSearchTool()
    ctx = services.context(web=await services.web_policy())
    request = WebSearchInput(query="latest freight news", provider=limited.name)
    for _ in range(4):
        assert not (await tool.execute(ctx, request)).ok
    first, _, _ = await plan(services, request.query)
    assert first["web"].selected and len(limited.queries) == 5
    second, _, _ = await plan(services, request.query)
    assert not second["web"].selected and "automatic routing" in second["web"].reason
    assert len(limited.queries) == 5
    [telemetry] = await services.store.list_source_telemetry(DEFAULT_PROJECT_ID)
    assert telemetry.demoted and telemetry.blocked_calls == 5

    services.search_providers = (fake_search,)
    ctx = services.context(web=await services.web_policy())
    assert not (await tool.execute(ctx, request)).ok
    assert len(limited.queries) == 6 and fake_search.queries == []
    assert (await tool.execute(ctx, request.model_copy(update={"provider": None}))).ok
    assert fake_search.queries == [request.query]
    assert (await tool.execute(ctx, request.model_copy(update={"provider": "unknown"}))).skipped
    await services.store.set_workspace_settings(WorkspaceSettings(web_search_enabled=False))
    assert (await tool.execute(services.context(web=await services.web_policy()), request)).skipped
    assert len(limited.queries) == 6 and fake_search.queries == [request.query]


async def test_source_plan_includes_current_date_utc_and_row_count(seeded: Services) -> None:
    import json
    from datetime import UTC, datetime

    bus = EventBus(seeded.store)
    thread = await seeded.store.create_thread("t")
    run_id = new_id("run")
    from omni_bi.models import Run, utcnow

    await seeded.store.create_run(
        Run(
            id=run_id,
            thread_id=thread.id,
            prompt="Total revenue in sample_sales",
            budget=RunBudget(),
            created_at=utcnow(),
            updated_at=utcnow(),
        )
    )
    policy = await seeded.web_policy()
    ctx = seeded.context(run_id, web=policy)
    routing_plan = await SourceRouter(seeded.registry, bus).plan(
        run_id, "Total revenue in sample_sales", ctx, policy.reason
    )
    parsed = json.loads(routing_plan.plan_text)
    assert parsed["current_date_utc"] == datetime.now(UTC).date().isoformat()
    assert parsed["datasets"][0]["table"] == "sample_sales"
    assert parsed["datasets"][0]["row_count"] == 96
