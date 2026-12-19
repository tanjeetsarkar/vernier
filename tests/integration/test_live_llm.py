"""Live acceptance run against a real OpenAI-compatible model (e.g. local Ollama).

Skipped by default. Run with::

    ollama pull qwen2.5:3b && ollama pull nomic-embed-text
    uv run pytest -m live

Model behaviour varies, so this checks the harness contract, not exact wording: the run routes,
uses real tools, stays within budget, and ends paused for approval or completed with an answer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omni_bi.config import Settings
from omni_bi.harness.runner import RunManager
from omni_bi.models import RunBudget
from omni_bi.services import build_services
from tests.conftest import FIXTURES
from tests.integration.test_hybrid_bi_scenario import SCENARIO_PROMPT

pytestmark = pytest.mark.live


async def test_live_hybrid_scenario(tmp_path: Path) -> None:
    settings = Settings(omni_data_dir=tmp_path / "data")
    if settings.llm_provider != "openai":
        pytest.skip("LLM_PROVIDER must be 'openai' (an OpenAI-compatible endpoint) for live runs")
    services = await build_services(settings)
    try:
        await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
        await services.ingest("rss_news", {"path": str(FIXTURES / "sample_news.xml")})
        runs = RunManager(services)
        thread = await services.store.create_thread("live")
        run = await runs.start(thread.id, SCENARIO_PROMPT, RunBudget(max_steps=10))
        await runs.wait(run.id)
        final = await services.store.get_run(run.id)
        assert final is not None
        assert final.status in {"completed", "awaiting_approval"}, final.error
        events = await services.store.list_events(run.id)
        types = {e.event_type for e in events}
        assert {"sources_planned", "step_started", "step_completed"} <= types
        assert any(e.event_type == "tool_call" for e in events)
        await runs.shutdown()
    finally:
        await services.close()
