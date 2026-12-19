"""API-level fixtures: an in-process app with lifespan and an httpx ASGI client."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from omni_bi.api.app import create_app
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.harness.runner import RunManager
from omni_bi.models import RunEvent
from omni_bi.services import Services
from tests.conftest import FIXTURES, TEST_DIM


def load_script(name: str = "mock_script_northeast.json") -> list[MockTurn]:
    return [MockTurn.model_validate(t) for t in json.loads((FIXTURES / name).read_text())]


@pytest.fixture
def use_script(seeded: Services) -> Callable[[list[MockTurn]], MockLLMClient]:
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


def runs_of(client: httpx.AsyncClient) -> RunManager:
    return client.app.state.runs  # type: ignore[attr-defined]


async def start_run(client: httpx.AsyncClient, prompt: str, **budget: Any) -> str:
    thread = (await client.post("/v1/threads", json={"title": "t"})).json()
    body: dict[str, Any] = {"prompt": prompt}
    if budget:
        body["budget"] = budget
    response = await client.post(f"/v1/threads/{thread['id']}/runs", json=body)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    await runs_of(client).wait(run_id)
    return run_id


def parse_sse(text: str) -> list[RunEvent]:
    events: list[RunEvent] = []
    for frame in text.split("\n\n"):
        data = [line[6:] for line in frame.splitlines() if line.startswith("data: ")]
        if data:
            events.append(RunEvent.model_validate_json(data[0]))
    return events


async def events_of(client: httpx.AsyncClient, run_id: str) -> list[RunEvent]:
    return [
        RunEvent.model_validate(e) for e in (await client.get(f"/v1/runs/{run_id}/events")).json()
    ]
