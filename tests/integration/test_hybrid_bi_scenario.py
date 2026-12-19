"""M5 reference scenario: the full hybrid BI loop on mixed data, plus public-web discovery.

All runs use the deterministic `MockLLMClient`; the router, tools, stores, approvals, and event
stream are real. `tests/integration/test_live_llm.py` runs the same question against a real model.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.models import RunEvent
from omni_bi.net.search import SearchResult
from omni_bi.services import Services
from tests.helpers import FakeSearch, Route, html_page
from tests.integration.conftest import events_of, load_script, start_run

SCENARIO_PROMPT = (
    "Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, "
    "and recommend whether to shift supplier allocation?"
)
Install = Callable[[list[MockTurn]], MockLLMClient]


def of_type(events: list[RunEvent], kind: str) -> list[dict[str, Any]]:
    return [e.payload for e in events if e.event_type == kind]


async def test_hybrid_bi_scenario(
    client: httpx.AsyncClient, use_script: Install, seeded: Services
) -> None:
    use_script(load_script())
    run_id = await start_run(client, SCENARIO_PROMPT)
    events = await events_of(client, run_id)

    # Routing found both the dataset (via the literal "Northeast" value) and the strike news.
    planned = of_type(events, "sources_planned")[0]
    selected = {c["kind"]: c for c in planned["candidates"] if c["selected"]}
    assert {"dataset", "document"} <= set(selected)
    assert "quantitative" in planned["intents"] and "explanatory" in planned["intents"]
    assert any(c["name"] == "sample_sales" and c["selected"] for c in planned["candidates"])

    # The measured fact is real: Northeast Q3 revenue is below Q2 in the fixture data.
    tools = [p["tool"] for p in of_type(events, "tool_call")]
    assert "duckdb_sql" in tools and "doc_search" in tools
    q = await seeded.analytics.execute_readonly_sql(
        "SELECT SUM(CASE WHEN quarter(month)=2 THEN revenue END), "
        "SUM(CASE WHEN quarter(month)=3 THEN revenue END) FROM sample_sales "
        "WHERE region='Northeast'",
        row_limit=5,
        timeout_seconds=5,
    )
    q2, q3 = q.rows[0]
    assert q3 < q2

    # A chart was rendered and a decision cites the dataset, the news document, and the chart.
    views = of_type(events, "view_spec")
    assert views and views[0]["kind"] == "chart"
    decision = (await client.get("/v1/decisions")).json()[0]
    prefixes = {e.split("_")[0] for e in decision["evidence_ids"]}
    assert {"ds", "doc", "viz"} <= prefixes
    detail = (await client.get(f"/v1/decisions/{decision['id']}")).json()
    assert {c["kind"] for c in detail["evidence"]} >= {"dataset", "document"}
    assert [v["kind"] for v in detail["views"]] == ["chart"]

    # Exporting is an action: the run pauses for approval and nothing is written yet.
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "awaiting_approval"
    assert events[-1].event_type == "approval_required"
    assert events[-1].payload["action"] == "export_report"
    assert not (seeded.settings.export_dir / f"{decision['id']}.md").exists()


async def test_public_discovery_when_workspace_opts_in(
    client: httpx.AsyncClient,
    use_script: Install,
    seeded: Services,
    fake_search: FakeSearch,
    fetch_routes: dict[str, Route],
) -> None:
    url = "https://public.example.org/competitor-expansion"
    fake_search._results = [
        SearchResult(title="Rival opens Northeast hub", url=url, snippet="Expansion news")
    ]
    fetch_routes[url] = (
        200,
        {"content-type": "text/html"},
        html_page("Rival opens Northeast hub", "A competitor opened a new distribution hub."),
    )
    opt_in = await client.put("/v1/workspace/settings", json={"web_search_enabled": True})
    assert opt_in.json()["web_search_effective"] is True
    use_script(
        [
            MockTurn.model_validate(
                {"tool_calls": [{"name": "web_fetch", "arguments": {"url": url}}]}
            ),
            MockTurn.model_validate(
                {"content": "A rival opened a Northeast hub [{{doc:Rival opens}}]."}
            ),
        ]
    )
    run_id = await start_run(client, "What is the latest competitor news for our market?")
    events = await events_of(client, run_id)

    planned = of_type(events, "sources_planned")[0]
    web = next(c for c in planned["candidates"] if c["kind"] == "web")
    assert web["selected"] and "outside world" in web["reason"]
    assert fake_search.queries and all("sample_sales" not in q for q in fake_search.queries)

    done = events[-1]
    assert done.event_type == "run_completed", done.payload
    citation = done.payload["citations"][0]
    assert citation["kind"] == "document" and not done.payload["unverified_ids"]
    doc = await seeded.store.get_document(citation["id"])
    assert doc is not None and doc.source_uri == url


async def test_web_is_skipped_visibly_without_opt_in(
    client: httpx.AsyncClient, use_script: Install, fake_search: FakeSearch
) -> None:
    use_script([MockTurn.model_validate({"content": "No public sources were consulted."})])
    run_id = await start_run(client, "What is the latest competitor news for our market?")
    planned = of_type(await events_of(client, run_id), "sources_planned")[0]
    web = next(c for c in planned["candidates"] if c["kind"] == "web")
    assert not web["selected"] and web["reason"].startswith("Skipped")
    assert fake_search.queries == []
