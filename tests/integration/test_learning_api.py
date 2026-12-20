"""The real harness and learning API share scoped, durable state."""

from collections.abc import Callable

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from tests.integration.conftest import events_of, load_script, runs_of, start_run

Install = Callable[[list[MockTurn]], MockLLMClient]


async def test_actual_sql_failure_recovers_and_endorsed_playbook_reuses_harness(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    bad = "SELECT SUM(CAST(region AS INTEGER)) AS regional_codes FROM sample_sales"
    good = bad.replace("CAST(", "TRY_CAST(")
    llm = use_script(
        [
            MockTurn(tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": bad}}]),
            MockTurn(tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": good}}]),
            MockTurn(tool_calls=[{"name": "list_sources", "arguments": {}}]),
            MockTurn(
                tool_calls=[{"name": "duckdb_sql", "arguments": {"sql": "SELECT 13 AS observed"}}]
            ),
            MockTurn(content="Measured regional codes where numeric."),
            MockTurn(content="Repeated safely."),
        ]
    )
    first = await start_run(client, "Compare regional codes in sample sales")
    events = await events_of(client, first)
    assert any(
        e.event_type == "tool_result" and e.payload.get("sql_failure") == "conversion"
        for e in events
    )
    endorsed = await client.post(f"/v1/runs/{first}/endorse", json={})
    assert endorsed.status_code == 201, endorsed.text
    await runs_of(client).reflector.drain()
    path = "/v1/projects/prj_default"
    found = (await client.get(f"{path}/adaptations")).json()
    sql = next(item for item in found if item["kind"] == "sql_pattern")
    assert sql["status"] == "active" and sql["evidence_run_ids"] == [first]
    [playbook] = (await client.get(f"{path}/playbooks")).json()
    assert playbook["status"] == "draft"
    assert [item["plugin_name"] for item in playbook["steps"]] == [
        "duckdb_sql",
        "list_sources",
        "duckdb_sql",
    ]
    assert all(not item["param_template"] for item in playbook["steps"])
    run_url = f"/v1/playbooks/{playbook['id']}/run"
    thread = (await client.post("/v1/threads", json={"title": "Playbook"})).json()["id"]
    assert (await client.post(run_url, json={"thread_id": thread})).status_code == 409
    activated = await client.post(f"/v1/playbooks/{playbook['id']}/activate")
    assert activated.status_code == 200 and activated.json()["status"] == "active"
    replay = await client.post(run_url, json={"thread_id": thread})
    assert replay.status_code == 201, replay.text
    await runs_of(client).wait(replay.json()["id"])
    assert "TRY_CAST(column AS target_type)" in llm.calls[-1][0][0]["content"]
    assert "duckdb_sql, list_sources, duckdb_sql" in llm.calls[-1][0][-1]["content"]
    [after] = (await client.get(f"{path}/playbooks")).json()
    assert after["times_used"] == 1
    draft_log = next(item for item in found if item["kind"] == "playbook_draft")
    assert (await client.post(f"/v1/adaptations/{draft_log['id']}/rollback")).status_code == 200
    assert (await client.post(run_url, json={"thread_id": thread})).status_code == 409


async def test_rejection_and_outcome_reviews_are_scoped_and_retry_safe(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script(load_script())
    run_id = await start_run(client, "Why did Q3 revenue dip in the Northeast region?")
    [approval] = (await client.get("/v1/approvals", params={"run_id": run_id})).json()
    note = "Verify public carrier records before exporting."
    resolved = await client.post(
        f"/v1/approvals/{approval['id']}/decide", json={"decision": "rejected", "note": note}
    )
    assert resolved.status_code == 200
    await runs_of(client).wait(run_id)
    records = "/v1/projects/prj_default/adaptations"
    [proposed] = (await client.get(records, params={"status": "pending_approval"})).json()
    assert proposed["after_json"]["rule_text"] == note

    [decision] = (await client.get("/v1/decisions", params={"run_id": run_id})).json()
    outcome = f"/v1/decisions/{decision['id']}/outcome"
    checked = await client.post(
        outcome, json={"outcome_status": "pending", "review_at": "2027-01-20T10:00:00Z"}
    )
    assert checked.status_code == 200 and checked.json()["review_at"].startswith("2027-01-20")
    lesson = {
        "outcome_status": "partial",
        "actual_outcome": "One route recovered",
        "lessons_learned": "Weight alternative freight routes separately.",
    }
    other = (await client.post("/v1/projects", json={"name": "Separate"})).json()["id"]
    assert (
        await client.post(outcome, params={"project_id": other}, json=lesson)
    ).status_code == 404
    for _ in range(2):
        result = await client.post(outcome, json=lesson)
        assert result.status_code == 200 and result.json()["review_at"].startswith("2027-01-20")
    await runs_of(client).reflector.drain()
    pending = (await client.get(records, params={"status": "pending_approval"})).json()
    assert {p["after_json"]["rule_text"] for p in pending} == {note, lesson["lessons_learned"]}
    drafted = next(p for p in pending if p["id"] != proposed["id"])
    dismissed = await client.post(f"/v1/adaptations/{drafted['id']}/dismiss")
    assert dismissed.status_code == 200 and dismissed.json()["status"] == "disabled"
    assert (await client.get(f"/v1/projects/{other}/adaptations")).json() == []
