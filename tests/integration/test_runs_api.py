"""M3 acceptance: live/replayable SSE, HITL approval, timeout, cancel, failures."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.services import Services
from tests.integration.conftest import events_of, load_script, parse_sse, runs_of, start_run

PROMPT = "Why did Northeast revenue drop in Q3 2024 and what should we do?"
Install = Callable[[list[MockTurn]], MockLLMClient]


async def test_full_run_pauses_then_completes_after_approval(
    client: httpx.AsyncClient, use_script: Install, seeded: Services
) -> None:
    use_script(load_script())
    run_id = await start_run(client, PROMPT)
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "awaiting_approval"
    events = await events_of(client, run_id)
    types = [e.event_type for e in events]
    assert types[0] == "run_started" and types[-1] == "approval_required"
    assert {
        "sources_planned",
        "step_started",
        "step_completed",
        "view_spec",
        "decision_created",
    } <= set(types)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    tools = [e.payload["tool"] for e in events if e.event_type == "tool_call"]
    assert tools == ["list_sources", "duckdb_sql", "doc_search", "create_view", "record_decision"]
    assert all(e.payload["ok"] for e in events if e.event_type == "tool_result")

    approval = (await client.get("/v1/approvals", params={"status": "pending"})).json()[0]
    assert approval["action_plugin"] == "export_report"
    decided = await client.post(
        f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"}
    )
    assert decided.status_code == 200
    await runs_of(client).wait(run_id)
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "completed", run
    done = (await events_of(client, run_id))[-1]
    kinds = {c["kind"] for c in done.payload["citations"]}
    assert done.event_type == "run_completed" and kinds == {"dataset", "document"}
    assert not done.payload["unverified_ids"]
    final = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    assert final["status"] == "approved" and final["execution_status"] == "succeeded"
    decision = (await client.get("/v1/decisions")).json()[0]
    assert (seeded.settings.export_dir / f"{decision['id']}.md").is_file()


async def test_provenance_is_captured_and_survives_the_approval_pause(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    script = load_script()
    expected_sql = script[1].tool_calls[0]["arguments"]["sql"]
    use_script(script)
    run_id = await start_run(client, PROMPT)
    paused = (await client.get(f"/v1/runs/{run_id}")).json()
    assert paused["provenance"]["sql_queries"] == [expected_sql]

    [view] = (await client.get(f"/v1/runs/{run_id}/views")).json()
    assert view["provenance"]["sql_queries"] == [expected_sql]
    assert {p["source_id"] for p in view["provenance"]["passages"]} == set(view["source_ids"])

    approval = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    await client.post(f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"})
    await runs_of(client).wait(run_id)
    done = (await events_of(client, run_id))[-1].payload
    prov = done["provenance"]
    assert prov["sql_queries"] == [expected_sql] and prov["total_rows"] == 96
    # Pill [N] is citations[N-1]; its passage is the verbatim evidence for that same source.
    assert [(p["citation_index"], p["source_id"]) for p in prov["passages"]] == [
        (i, c["id"]) for i, c in enumerate(done["citations"], 1)
    ]
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["provenance"] == prov


async def test_stream_replays_from_last_event_id_without_gaps(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script(load_script())
    run_id = await start_run(client, PROMPT)
    response = await client.get(f"/v1/runs/{run_id}/stream", headers={"Last-Event-ID": "2"})
    assert response.headers["content-type"].startswith("text/event-stream")
    streamed = parse_sse(response.text)
    stored = await events_of(client, run_id)
    assert [e.seq for e in streamed] == [e.seq for e in stored if e.seq > 2]
    assert streamed[0].seq == 3 and streamed[-1].event_type == "approval_required"
    assert "id: 3\nevent: " in response.text


async def test_reject_informs_model_without_executing(
    client: httpx.AsyncClient, use_script: Install, seeded: Services
) -> None:
    llm = use_script(load_script())
    run_id = await start_run(client, PROMPT)
    approval = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    await client.post(
        f"/v1/approvals/{approval['id']}/decide", json={"decision": "rejected", "note": "not yet"}
    )
    await runs_of(client).wait(run_id)
    assert (await client.get(f"/v1/runs/{run_id}")).json()["status"] == "completed"
    after = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    assert after["execution_status"] == "not_started"
    assert not list(seeded.settings.export_dir.glob("*.md"))
    last_messages = llm.calls[-1][0]
    assert any("rejected by user: not yet" in str(m.get("content")) for m in last_messages)


async def test_concurrent_approvals_execute_action_once(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script(load_script())
    run_id = await start_run(client, PROMPT)
    approval = (await client.get("/v1/approvals", params={"run_id": run_id})).json()[0]
    url = f"/v1/approvals/{approval['id']}/decide"
    results = await asyncio.gather(
        *(client.post(url, json={"decision": "approved"}) for _ in range(3))
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409]
    await runs_of(client).wait(run_id)
    exports = [
        e
        for e in await events_of(client, run_id)
        if e.event_type == "tool_call" and e.payload["tool"] == "export_report"
    ]
    assert len(exports) == 1


async def test_run_is_not_capped_by_step_or_tool_call_limits(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    looping = [
        MockTurn(
            tool_calls=[
                {"name": "list_sources", "arguments": {}},
                {"name": "list_sources", "arguments": {}},
            ]
        )
        for _ in range(14)
    ]
    use_script([*looping, MockTurn(content="Completed after extended research.")])
    run_id = await start_run(client, PROMPT)
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "completed", run
    assert "budget" not in run
    assert run["steps_used"] == 15 and run["tool_calls_used"] == 28
    events = await events_of(client, run_id)
    assert "budget" not in events[0].payload
    llm_steps = [
        e.payload["details"]
        for e in events
        if e.event_type == "step_completed" and e.payload["summary"].startswith(("Next:", "Answer"))
    ]
    assert llm_steps and all(
        " of " not in d["value"] for details in llm_steps for d in details if d["label"] == "Step"
    )


async def test_run_respects_default_timeout_seconds(
    client: httpx.AsyncClient, use_script: Install, seeded: Services
) -> None:
    from omni_bi.runtime_settings import RuntimeConfigCache
    from vernier_contracts.settings_v2 import RuntimeLimitsConfig

    original_cfg = seeded.runtime_config
    seeded.runtime_config = RuntimeConfigCache(
        RuntimeLimitsConfig.model_construct(
            **{**RuntimeLimitsConfig().model_dump(), "wall_clock_seconds": 1}
        )
    )
    try:
        use_script([MockTurn(content="slow", delay_ms=2500)])
        run_id = await start_run(client, PROMPT)
    finally:
        seeded.runtime_config = original_cfg
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "failed"
    assert run["error"] == "timeout: exceeded active time limit (1s)"


async def test_cancel_running_run(client: httpx.AsyncClient, use_script: Install) -> None:
    use_script([MockTurn(content="slow", delay_ms=5000)])
    thread = (await client.post("/v1/threads", json={})).json()
    run_id = (
        await client.post(f"/v1/threads/{thread['id']}/runs", json={"prompt": PROMPT})
    ).json()["id"]
    for _ in range(100):
        if any(
            e.event_type == "step_started" and e.payload["kind"] == "llm"
            for e in await events_of(client, run_id)
        ):
            break
        await asyncio.sleep(0.02)
    cancelled = await client.post(f"/v1/runs/{run_id}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    events = await events_of(client, run_id)
    assert events[-1].event_type == "run_cancelled"
    assert any(
        e.event_type == "step_completed" and e.payload["status"] == "cancelled" for e in events
    )
    assert (await client.post(f"/v1/runs/{run_id}/cancel")).status_code == 409


async def test_llm_failure_fails_run_visibly(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script([MockTurn(raise_error="provider unavailable")])
    run_id = await start_run(client, PROMPT)
    run = (await client.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "failed" and run["error"] == "llm_error: provider unavailable"
    events = await events_of(client, run_id)
    assert events[-1].event_type == "run_failed"
    assert any(e.event_type == "step_completed" and e.payload["status"] == "error" for e in events)


async def test_bad_tool_calls_are_visible_and_run_continues(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    use_script(
        [
            MockTurn(
                tool_calls=[
                    {"name": "rm_rf", "arguments": {}},
                    {"name": "duckdb_sql", "arguments": {"nope": 1}},
                ]
            ),
            MockTurn(content="Done."),
        ]
    )
    run_id = await start_run(client, PROMPT)
    events = await events_of(client, run_id)
    failures = [
        e.payload["summary"]
        for e in events
        if e.event_type == "tool_result" and not e.payload["ok"]
    ]
    assert len(failures) == 2 and "unknown or unavailable tool" in failures[0]
    assert (await client.get(f"/v1/runs/{run_id}")).json()["status"] == "completed"


async def test_events_never_contain_prompt_secrets_or_rows(
    client: httpx.AsyncClient, use_script: Install
) -> None:
    secret = "sk-live-abcdefghijklmnop1234"
    use_script(
        [
            MockTurn(
                tool_calls=[
                    {
                        "name": "duckdb_sql",
                        "arguments": {
                            "sql": "SELECT supplier, SUM(revenue) AS total_rev FROM sample_sales GROUP BY supplier",
                            "purpose": f"token={secret}",
                        },
                    }
                ]
            ),
            MockTurn(content="Done."),
        ]
    )
    run_id = await start_run(
        client, f"Supplier revenue please. My key is {secret} and email bob@corp.com"
    )
    blob = json.dumps([e.model_dump(mode="json") for e in await events_of(client, run_id)])
    assert (
        secret not in blob and "bob@corp.com" not in blob and "Supplier revenue please" not in blob
    )
    assert "Acme Logistics" not in blob.split('"tool_result"')[-1]


async def test_progress_is_streamed_while_model_is_still_working(seeded: Services) -> None:
    from omni_bi.harness.runner import RunManager

    seeded.llm = MockLLMClient([MockTurn(content="answer", delay_ms=400)], embedding_dim=64)
    manager = RunManager(seeded)
    thread = await seeded.store.create_thread("t")
    run = await manager.start(thread.id, PROMPT)
    seen: list[str] = []
    async with manager.bus.subscribe(run.id) as queue:
        while True:
            event = await asyncio.wait_for(queue.get(), timeout=5)
            seen.append(event.event_type)
            if event.event_type == "step_started" and event.payload["kind"] == "llm":
                status = (await seeded.store.get_run(run.id)).status  # type: ignore[union-attr]
                break
    assert status == "running" and "sources_planned" in seen
    await manager.wait(run.id)
