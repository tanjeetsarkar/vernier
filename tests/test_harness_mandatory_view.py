"""Integration tests enforcing Milestone 3 invariants in `RunEngine`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.net.search import SearchResult
from omni_bi.services import Services
from tests.conftest import TEST_DIM
from tests.helpers import FakeSearch, Route
from tests.integration.conftest import events_of, load_script, runs_of, start_run

Install = Callable[[list[MockTurn]], MockLLMClient]


@pytest.fixture
def use_script(seeded: Services) -> Install:
    def install(turns: list[MockTurn]) -> MockLLMClient:
        seeded.llm = MockLLMClient(turns, embedding_dim=TEST_DIM)
        return seeded.llm

    return install


@pytest.fixture
async def client(seeded: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(services=seeded)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.app = app  # type: ignore[attr-defined]
            yield c

PRICING_HTML = (
    b"<html><head><title>GPU Cloud Pricing 2026</title></head><body><article>"
    b"<h1>GPU Cloud Pricing 2026</h1>"
    b"<p>Hourly H100 pricing across major self-service cloud providers in 2026.</p>"
    b"<table><tr><th>Provider</th><th>Hourly Price</th></tr>"
    b"<tr><td>AlphaCloud</td><td>2.49</td></tr>"
    b"<tr><td>BetaCompute</td><td>3.10</td></tr></table>"
    b"</article></body></html>"
)


def _types(events: list[Any]) -> list[str]:
    return [e.event_type for e in events]


async def test_text_only_run_synthesizes_brief_and_emits_view_created_before_completed(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script([MockTurn(content="Qualitative answer with no tool calls.")])
    run_id = await start_run(client, "Summarize the situation in plain text.")
    events = await events_of(client, run_id)
    types = _types(events)
    assert "view_created" in types
    assert types.index("view_created") < types.index("run_completed")

    vc = next(e.payload for e in events if e.event_type == "view_created")
    assert vc["kind"] == "brief" and vc["synthesized"] is True
    done = next(e.payload for e in events if e.event_type == "run_completed")
    assert done["view_spec_ids"] == [vc["view_id"]]
    assert "provenance_summary" in done

    views = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert len(views) == 1 and views[0]["kind"] == "brief"
    assert "Qualitative answer" in views[0]["spec"]["markdown"]


async def test_sql_only_runs_synthesize_kpi_strip_chart_and_table(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    cases = [
        (
            "SELECT SUM(revenue) AS total_rev, COUNT(*) AS rows_n FROM sample_sales",
            "kpi_strip",
        ),
        (
            "SELECT region, SUM(revenue) AS total_rev FROM sample_sales GROUP BY region ORDER BY region",
            "chart",
        ),
        (
            "SELECT DISTINCT supplier, region FROM sample_sales ORDER BY supplier, region LIMIT 5",
            "table",
        ),
    ]
    for sql, expected_kind in cases:
        use_script(
            [
                MockTurn(tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": sql}}]),
                MockTurn(content="Done."),
            ]
        )
        run_id = await start_run(client, f"Check {expected_kind}")
        events = await events_of(client, run_id)
        vc = next(e.payload for e in events if e.event_type == "view_created")
        assert vc["kind"] == expected_kind and vc["synthesized"] is True
        assert _types(events).index("view_created") < _types(events).index("run_completed")
        views = (await client.get(f"/v1/runs/{run_id}/views")).json()
        assert len(views) == 1 and views[0]["kind"] == expected_kind
        assert views[0]["provenance"]["sql_queries"] == [sql]


async def test_explicit_create_view_is_not_duplicated(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script(
        [
            MockTurn(
                tool_calls=[
                    {
                        "name": "create_view",
                        "arguments": {
                            "kind": "brief",
                            "title": "Explicit brief",
                            "params": {"markdown": "Explicit content."},
                            "source_ids": [],
                        },
                    }
                ]
            ),
            MockTurn(content="See brief."),
        ]
    )
    run_id = await start_run(client, "Make a brief.")
    events = await events_of(client, run_id)
    views = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert len(views) == 1 and views[0]["title"] == "Explicit brief"
    vc_events = [e.payload for e in events if e.event_type == "view_created"]
    assert len(vc_events) == 1 and vc_events[0]["synthesized"] is False
    assert vc_events[0]["view_id"] == views[0]["id"]


async def test_missing_data_query_auto_organizes_web_and_exposes_parquet_table(
    client: httpx.AsyncClient,
    use_script: Install,
    fake_search: FakeSearch,
    fetch_routes: dict[str, Route],
    seeded: Services,
) -> None:
    url = "https://public.example.org/gpu-cloud-pricing"
    fake_search._results = [
        SearchResult(title="GPU Cloud Pricing 2026", url=url, snippet="Hourly H100 rates")
    ]
    fetch_routes[url] = (200, {"content-type": "text/html"}, PRICING_HTML)
    assert (
        await client.put("/v1/workspace/settings", json={"web_search_enabled": True})
    ).status_code == 200

    # First turn produces plain text — Stage 2 must still organize web data + Parquet table,
    # LLM must see the new table in DATASET PROFILES, and Stage 4 must emit a ViewSpec.
    llm = use_script([MockTurn(content="AlphaCloud is cheaper than BetaCompute.")])
    run_id = await start_run(client, "Compare H100 hourly pricing across cloud providers")
    events = await events_of(client, run_id)
    types = _types(events)
    assert "data_organized" in types
    assert "view_created" in types
    assert types.index("data_organized") < types.index("view_created") < types.index("run_completed")

    org = next(e.payload for e in events if e.event_type == "data_organized")
    assert org["coverage"] == "MISSING"
    assert org["source_count"] == 1
    assert org["extracted_table"] is not None
    table_name = org["extracted_table"]["table_name"]
    assert table_name.startswith("web_extracted_")
    assert org["extracted_table"]["row_count"] == 2

    # Secrets / raw HTML never leak into events.
    event_blob = json.dumps([e.model_dump(mode="json") for e in events])
    assert "<html>" not in event_blob
    assert "AlphaCloud is cheaper than BetaCompute" not in event_blob.split('"run_completed"')[0]

    # LLM system prompt received the newly materialized table schema.
    system_prompt = llm.calls[0][0][0]["content"]
    assert table_name in system_prompt

    # ViewSpec was persisted and linked from run_completed.
    done = next(e.payload for e in events if e.event_type == "run_completed")
    views = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert len(views) == 1 and done["view_spec_ids"] == [views[0]["id"]]
    # Organized web doc is recorded in view sources and dataset exists in store.
    assert views[0]["source_ids"] == org["doc_ids"]
    ds = await seeded.store.get_dataset(org["extracted_table"]["dataset_id"])
    assert ds is not None and ds.active_snapshot_path is not None


async def test_mandatory_view_survives_approval_pause_and_resume(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    # Run calls duckdb_sql -> record_decision -> export_report (no create_view!), pauses,
    # resumes after approval, and finishes with a synthesized chart ViewSpec.
    script = load_script()
    no_view_script = [
        turn
        for turn in script
        if not any(tc["name"] == "create_view" for tc in turn.tool_calls)
    ]
    # Remove unresolved {{viz:last}} placeholder inside record_decision.
    for turn in no_view_script:
        for tc in turn.tool_calls:
            if tc["name"] == "record_decision":
                tc["arguments"]["evidence_ids"] = [
                    eid for eid in tc["arguments"]["evidence_ids"] if "viz:" not in eid
                ]
    use_script(no_view_script)
    run_id = await start_run(client, "Why did Northeast revenue drop in Q3 2024?")
    approval = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    await client.post(f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"})
    await runs_of(client).wait(run_id)

    events = await events_of(client, run_id)
    types = _types(events)
    assert "view_created" in types
    assert types.index("view_created") < types.index("run_completed")
    vc = next(e.payload for e in events if e.event_type == "view_created")
    assert vc["kind"] == "chart" and vc["synthesized"] is True
    views = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert len(views) == 1 and views[0]["id"] == vc["view_id"]
