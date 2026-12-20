"""M10: the whole v0.2 loop through the API with the scripted v0.2 scenario.

CSV + RSS ingest -> auto-digest and starter chips -> endorsed metric -> run started from a chip
-> lookup_semantic + SQL + doc search -> kpi_strip, chart, anomaly_card and the other mobile view
kinds -> decision -> HITL approval -> cited answer with provenance.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from tests.integration.conftest import events_of, load_script, runs_of, start_run

Install = Callable[[list[MockTurn]], MockLLMClient]
SCRIPT = "mock_script_v02_mobile.json"


async def test_v02_hybrid_scenario_end_to_end(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    starter = (await client.get("/v1/workspace/starter-state")).json()
    assert {d["source_kind"] for d in starter["digests"]} == {"dataset", "document"}
    chip = starter["starter_questions"][0]
    assert chip["intent_hint"] == "hybrid"

    metric = await client.post(
        "/v1/semantic",
        json={
            "kind": "metric",
            "name": "net_revenue",
            "description": "Revenue after refunds; this sample has none, so SUM(revenue).",
            "dataset_name": "sample_sales",
            "sql_expression": "SUM(revenue)",
            "synonyms": ["net sales"],
        },
    )
    assert metric.status_code == 201

    use_script(load_script(SCRIPT))
    run_id = await start_run(client, chip["prompt"])
    assert (await client.get(f"/v1/runs/{run_id}")).json()["status"] == "awaiting_approval"

    events = await events_of(client, run_id)
    lookup = next(e for e in events if e.event_type == "tool_result")
    assert lookup.payload["tool"] == "lookup_semantic" and lookup.payload["ok"]
    assert {"label": "metric", "value": "net_revenue"} in lookup.payload["details"]
    assert all(e.payload["ok"] for e in events if e.event_type == "tool_result")

    views = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert [v["kind"] for v in views] == [
        "kpi_strip",
        "chart",
        "anomaly_card",
        "table",
        "graph",
        "card_list",
        "comparison_matrix",
        "ego_explorer",
    ]
    assert all(v["provenance"]["sql_queries"] for v in views)
    anomaly = views[2]
    assert anomaly["spec"]["suggested_prompt"]
    assert {p["source_id"] for p in anomaly["provenance"]["passages"]} == set(anomaly["source_ids"])

    approval = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    assert approval["action_plugin"] == "export_report"
    await client.post(f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"})
    await runs_of(client).wait(run_id)

    done = (await events_of(client, run_id))[-1]
    assert done.event_type == "run_completed"
    assert {c["kind"] for c in done.payload["citations"]} == {"dataset", "document"}
    prov = done.payload["provenance"]
    assert prov["total_rows"] == 96 and prov["uncertainty_flags"] == []
    assert [p["citation_index"] for p in prov["passages"]] == [1, 2]
    decision = (await client.get("/v1/decisions")).json()[0]
    assert decision["title"] == "Add a secondary Northeast carrier"
