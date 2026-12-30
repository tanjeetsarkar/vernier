"""Tests for Harness step lifecycle events (frontend timeline contract) and LLM retry/errors."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from vernier_contracts.jobs import RunJob
from vernier_contracts.rpc import (
    InternalToolResponse,
    InternalToolSpec,
    ProjectIntelSnapshot,
    RunCommitResponse,
)
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import HarnessLLMError, MockHarnessLLM, MockTurn, OpenAIHarnessLLM
from vernier_harness.loop import HarnessLoop
from vernier_harness.pg_store import HarnessPgStore
from vernier_harness.tools import CoreRpcClient


class _FakePg:
    def __init__(self) -> None:
        self.checkpoints: list[Any] = []

    async def get_run_status(self, run_id: str) -> str:
        return "running"

    async def update_run_state(self, run_id: str, **kwargs: Any) -> None:
        del run_id, kwargs

    async def load_latest_checkpoint(self, run_id: str) -> None:
        del run_id
        return None

    async def save_checkpoint(self, cp: Any) -> None:
        self.checkpoints.append(cp)

    async def get_memory(self, scope: str, owner_id: str) -> None:
        del scope, owner_id
        return None

    async def list_active_skills(self, project_id: str) -> list[Any]:
        del project_id
        return []

    async def get_thread_memory_and_recent_turns(
        self, thread_id: str, exclude_run_id: str, limit: int = 3
    ) -> tuple[str, list[dict[str, str]]]:
        del thread_id, exclude_run_id, limit
        return "", []

    async def record_llm_usage(self, **kwargs: Any) -> None:
        del kwargs


def _fake_jwt(capabilities: list[str]) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode()
    payload = (
        base64.urlsafe_b64encode(json.dumps({"capabilities": capabilities}).encode())
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{payload}.sig"


class _FakeRpc:
    token = _fake_jwt(["intelligence:read", "research:run"])

    async def ensure_fresh_token(self) -> None:
        return None

    async def list_tools(self) -> list[InternalToolSpec]:
        return [
            InternalToolSpec(
                name="doc_search",
                description="Search docs",
                category="tool",
                parameters={"type": "object", "properties": {"query": {"type": "string"}}},
            )
        ]

    async def get_project_intel(self, project_id: str) -> ProjectIntelSnapshot:
        return ProjectIntelSnapshot(project_id=project_id, tier1_text="", datasets=[])

    async def execute_tool(self, req: Any) -> InternalToolResponse:
        del req
        return InternalToolResponse(
            ok=True,
            summary="1 matching document(s)",
            details=[{"label": "Mode", "value": "keyword"}],
            citations=["doc_00000000000000000000000000000001"],
        )

    async def commit_run(self, run_id: str, req: Any) -> RunCommitResponse:
        return RunCommitResponse(run_id=run_id, final_answer=req.final_answer)


async def test_harness_loop_emits_step_lifecycle_matching_timeline_contract() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def publish(run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        del run_id
        events.append((event_type, payload))

    llm = MockHarnessLLM(
        [
            MockTurn(tool_calls=[{"name": "doc_search", "arguments": {"query": "security"}}]),
            MockTurn(content="Found [doc_00000000000000000000000000000001]."),
        ]
    )
    loop = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, _FakePg()),
        llm=llm,
        rpc=cast(CoreRpcClient, _FakeRpc()),
        publish_event=publish,
    )
    job = RunJob(
        run_id="run_test",
        thread_id="thr_test",
        project_id="prj_default",
        user_id="alice",
        prompt="Summarize docs",
        principal_token="fake.jwt.token",
        idempotency_key="run:run_test:init",
    )
    assert await loop.execute(job) == "completed"

    started_ids = {p["step_id"] for et, p in events if et == "step_started"}
    completed_ids = {p["step_id"] for et, p in events if et == "step_completed"}
    assert started_ids
    assert started_ids == completed_ids

    tool_calls = [p for et, p in events if et == "tool_call"]
    tool_results = [p for et, p in events if et == "tool_result"]
    assert len(tool_calls) == 1 and len(tool_results) == 1
    assert tool_calls[0]["step_id"] in started_ids
    assert tool_results[0]["step_id"] == tool_calls[0]["step_id"]
    assert tool_results[0]["ok"] is True
    assert tool_results[0]["citations"] == ["doc_00000000000000000000000000000001"]

    tool_step_id = tool_calls[0]["step_id"]
    tool_step_seq = [et for et, p in events if p.get("step_id") == tool_step_id]
    assert tool_step_seq == ["step_started", "tool_call", "tool_result", "step_completed"]

    # Verify synthesis step completed strictly BEFORE commit_run can emit run_completed.
    synth_done = [
        i for i, (et, p) in enumerate(events) if et == "step_completed" and p.get("summary", "").startswith("Verified ")
    ]
    assert synth_done


async def test_harness_loop_closes_verify_before_commit_and_reports_per_run_token_budget() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    commit_saw_closed_verify = False

    async def publish(run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        del run_id
        events.append((event_type, payload))

    class _CheckingRpc(_FakeRpc):
        async def commit_run(self, run_id: str, req: Any) -> RunCommitResponse:
            nonlocal commit_saw_closed_verify
            started = {p["step_id"] for et, p in events if et == "step_started"}
            completed = {p["step_id"] for et, p in events if et == "step_completed"}
            commit_saw_closed_verify = started == completed and bool(started)
            return RunCommitResponse(run_id=run_id, final_answer=req.final_answer)

    loop = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, _FakePg()),
        llm=MockHarnessLLM([MockTurn(content="All set.")]),
        rpc=cast(CoreRpcClient, _CheckingRpc()),
        publish_event=publish,
    )
    job = RunJob(
        run_id="run_verify_order",
        thread_id="thr_test",
        project_id="prj_default",
        user_id="alice",
        prompt="Summarize",
        principal_token=_fake_jwt(["intelligence:read", "research:run"]),
        idempotency_key="run:run_verify_order:init",
    )
    assert await loop.execute(job) == "completed"
    assert commit_saw_closed_verify is True

    # Per-run max_tokens error clearly distinguishes per-run cap and records tokens_used.
    recorded: dict[str, Any] = {}

    class _RecordingPg(_FakePg):
        async def update_run_state(self, run_id: str, **kwargs: Any) -> None:
            del run_id
            recorded.update(kwargs)

    class _HeavyLLM(MockHarnessLLM):
        async def chat(
            self,
            messages: Any,
            tools: Any,
            *,
            tier: Any = "primary",
            temperature: float = 0.2,
            timeout_seconds: float | None = None,
        ) -> Any:
            del messages, tools, tier, temperature, timeout_seconds
            from vernier_harness.llm import HarnessLLMResponse, HarnessToolCall

            return HarnessLLMResponse(
                content=None,
                tool_calls=[HarnessToolCall(id="c1", name="doc_search", arguments='{"query":"x"}')],
                prompt_tokens=150,
                completion_tokens=10,
            )

    from vernier_contracts.jobs import RunBudget

    loop_budget = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, _RecordingPg()),
        llm=_HeavyLLM(),
        rpc=cast(CoreRpcClient, _FakeRpc()),
        publish_event=publish,
    )
    budget_job = job.model_copy(
        update={
            "run_id": "run_tok",
            "budget": RunBudget(max_tokens=100),
            "idempotency_key": "run:run_tok:init",
        }
    )
    assert await loop_budget.execute(budget_job) == "failed"
    assert "per-run max_tokens reached" in str(recorded.get("error"))
    assert recorded.get("tokens_used") == 160


async def test_harness_loop_closes_llm_step_on_error() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def publish(run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        del run_id
        events.append((event_type, payload))

    class _FailingLLM(MockHarnessLLM):
        async def chat(
            self,
            messages: Any,
            tools: Any,
            *,
            tier: Any = "primary",
            temperature: float = 0.2,
            timeout_seconds: float | None = None,
        ) -> Any:
            del messages, tools, tier, temperature, timeout_seconds
            raise HarnessLLMError("NotFoundError (HTTP 404): Provider returned error")

    loop = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, _FakePg()),
        llm=_FailingLLM(),
        rpc=cast(CoreRpcClient, _FakeRpc()),
        publish_event=publish,
    )
    job = RunJob(
        run_id="run_fail",
        thread_id="thr_test",
        project_id="prj_default",
        user_id="alice",
        prompt="Trigger error",
        principal_token=_fake_jwt(["intelligence:read", "research:run"]),
        idempotency_key="run:run_fail:init",
    )
    assert await loop.execute(job) == "failed"
    started_ids = {p["step_id"] for et, p in events if et == "step_started"}
    completed = [p for et, p in events if et == "step_completed"]
    assert started_ids == {p["step_id"] for p in completed}
    assert any(p["status"] == "error" and "HTTP 404" in p["summary"] for p in completed)
    assert events[-1][0] == "run_failed"


class _FakeProviderError(RuntimeError):
    def __init__(self, status_code: int, message: str, body: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _make_completion(text: str = "ok") -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=[]))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


async def test_openai_harness_llm_retries_transient_404_and_drops_temperature() -> None:
    calls: list[dict[str, Any]] = []

    async def fake_create(**kwargs: Any) -> Any:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            raise _FakeProviderError(
                404,
                "Error code: 404 - Provider returned error",
                body={
                    "error": {
                        "message": "Provider returned error",
                        "metadata": {"provider_name": "Demo", "raw": "upstream 404"},
                    }
                },
            )
        if len(calls) == 2:
            raise _FakeProviderError(
                400,
                "Unsupported parameter: temperature",
                body={"error": {"message": "temperature is not supported", "param": "temperature"}},
            )
        return _make_completion("recovered")

    llm = OpenAIHarnessLLM(
        base_url="http://localhost:1/v1",
        api_key="test",
        model="openrouter/free",
        max_transient_retries=2,
        retry_base_delay_seconds=0.0,
    )
    llm._client = SimpleNamespace(  # type: ignore[assignment]
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )

    resp = await llm.chat([{"role": "user", "content": "hi"}], [])
    assert resp.content == "recovered"
    assert len(calls) == 3
    assert "temperature" in calls[0]
    assert "temperature" not in calls[2]


async def test_openai_harness_llm_surfaces_metadata_without_retrying_permanent_404() -> None:
    attempts = 0

    async def fake_create(**kwargs: Any) -> Any:
        nonlocal attempts
        del kwargs
        attempts += 1
        raise _FakeProviderError(
            404,
            "Error code: 404 - Not found",
            body={
                "error": {
                    "message": "Model does not exist",
                    "metadata": {"provider_name": "OpenRouter", "raw": "unknown model slug"},
                }
            },
        )

    llm = OpenAIHarnessLLM(
        base_url="http://localhost:1/v1",
        api_key="test",
        model="bad/model",
        max_transient_retries=2,
        retry_base_delay_seconds=0.0,
    )
    llm._client = SimpleNamespace(  # type: ignore[assignment]
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )

    with pytest.raises(HarnessLLMError) as exc_info:
        await llm.chat([{"role": "user", "content": "hi"}], [])
    assert attempts == 1
    assert "Model does not exist" in str(exc_info.value)
    assert "provider=OpenRouter" in str(exc_info.value)
    assert "unknown model slug" in str(exc_info.value)


async def test_harness_loop_idempotent_on_completed_status_and_commit_timeout() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def publish(run_id: str, event_type: str, payload: dict[str, Any]) -> None:
        del run_id
        events.append((event_type, payload))

    # 1) Reclaimed entry for an already-completed run returns immediately without LLM calls.
    class _DonePg(_FakePg):
        async def get_run_status(self, run_id: str) -> str:
            del run_id
            return "completed"

    llm_unused = MockHarnessLLM([MockTurn(content="should not run")])
    loop_done = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, _DonePg()),
        llm=llm_unused,
        rpc=cast(CoreRpcClient, _FakeRpc()),
        publish_event=publish,
    )
    job = RunJob(
        run_id="run_done",
        thread_id="thr_test",
        project_id="prj_default",
        user_id="alice",
        prompt="Already done",
        principal_token=_fake_jwt(["intelligence:read", "research:run"]),
        idempotency_key="run:run_done:init",
    )
    assert await loop_done.execute(job) == "completed"
    assert llm_unused.call_count == 0

    # 2) HTTP ReadTimeout on commit confirms DB status='completed' instead of leaving for reclaim.
    class _FlipsCompletedPg(_FakePg):
        def __init__(self) -> None:
            super().__init__()
            self.status = "running"

        async def get_run_status(self, run_id: str) -> str:
            del run_id
            return self.status

    pg_flip = _FlipsCompletedPg()

    class _TimeoutCommitRpc(_FakeRpc):
        async def commit_run(self, run_id: str, req: Any) -> RunCommitResponse:
            del run_id, req
            pg_flip.status = "completed"
            raise httpx.ReadTimeout("commit timed out after Core wrote completion")

    loop_timeout = HarnessLoop(
        settings=HarnessSettings(_env_file=None),  # pyright: ignore[reportCallIssue]
        pg=cast(HarnessPgStore, pg_flip),
        llm=MockHarnessLLM([MockTurn(content="Final answer.")]),
        rpc=cast(CoreRpcClient, _TimeoutCommitRpc()),
        publish_event=publish,
    )
    assert await loop_timeout.execute(job) == "completed"
