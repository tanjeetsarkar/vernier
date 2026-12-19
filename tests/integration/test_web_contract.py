"""Frontend contract: the UI's event fixture must match what the backend actually emits.

`web/src/lib/__fixtures__/northeast_events.json` drives the UI reducer's unit tests. This test
replays the same scripted run and fails if any event type or payload field drifts, so the
frontend can't silently fall out of sync. Regenerate with ``OMNI_UPDATE_WEB_FIXTURE=1``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from omni_bi.harness.llm import MockLLMClient, MockTurn
from tests.integration.conftest import events_of, load_script, runs_of, start_run
from tests.integration.test_hybrid_bi_scenario import SCENARIO_PROMPT

FIXTURE = Path(__file__).parents[2] / "web/src/lib/__fixtures__/northeast_events.json"


def shape(events: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    return [(e["event_type"], sorted(e["payload"])) for e in events]


async def test_web_event_fixture_matches_backend(
    client: httpx.AsyncClient, use_script: Callable[[list[MockTurn]], MockLLMClient]
) -> None:
    use_script(load_script())
    run_id = await start_run(client, SCENARIO_PROMPT)
    approval = (await client.get(f"/v1/runs/{run_id}/approvals")).json()[0]
    await client.post(f"/v1/approvals/{approval['id']}/decide", json={"decision": "approved"})
    await runs_of(client).wait(run_id)
    events = [e.model_dump(mode="json") for e in await events_of(client, run_id)]
    if os.environ.get("OMNI_UPDATE_WEB_FIXTURE"):
        FIXTURE.write_text(json.dumps(events, indent=1) + "\n")
    assert shape(json.loads(FIXTURE.read_text())) == shape(events)
