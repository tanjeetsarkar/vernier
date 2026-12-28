"""Test that `/internal/v1/runs/{run_id}/commit` extracts ontology when Harness omits triples."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from pydantic import SecretStr

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient, MockTurn
from omni_bi.models import Run, new_id, utcnow
from omni_bi.security.auth import AuthPrincipal
from omni_bi.security.principal_jwt import sign_principal_token
from omni_bi.services import build_services
from tests.conftest import TEST_DIM
from vernier_contracts.principal import PRINCIPAL_HEADER

TEST_SECRET = "o" * 48


async def test_commit_run_extracts_ontology_when_triples_omitted(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
        internal_jwt_secret=SecretStr(TEST_SECRET),
    )
    triple_payload = json.dumps(
        {
            "triples": [
                {
                    "source": "Acme Corp",
                    "source_type": "Company",
                    "relation": "OWNS",
                    "target": "Cloud Platform",
                    "target_type": "Product",
                    "quote": "Acme Corp owns Cloud Platform.",
                }
            ]
        }
    )
    svc = await build_services(
        settings, llm=MockLLMClient([MockTurn(content=triple_payload)])
    )
    try:
        app = create_app(settings, services=svc)
        app.state.services = svc
        thr = await svc.store.create_thread("ontology")
        run = Run(
            id=new_id("run"),
            thread_id=thr.id,
            project_id="prj_default",
            prompt="Analyze Acme Corp",
            status="running",
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        await svc.store.create_run(run)
        tok = sign_principal_token(
            AuthPrincipal(subject="alice", role="analyst"),
            settings,
            project_id="prj_default",
            run_id=run.id,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            resp = await client.post(
                f"/internal/v1/runs/{run.id}/commit",
                headers={PRINCIPAL_HEADER: f"Bearer {tok}"},
                json={
                    "final_answer": "Acme Corp owns Cloud Platform.",
                    "observed_ids": [],
                    "update_living_report": True,
                },
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ontology_nodes_added"] == 2
        assert body["ontology_edges_added"] == 1

        nodes = await svc.store.list_ontology_nodes("prj_default")
        edges = await svc.store.list_ontology_edges("prj_default")
        assert len(nodes) == 2 and len(edges) == 1
        events = await svc.store.list_events(run.id)
        assert any(e.event_type == "ontology_updated" for e in events)
    finally:
        await svc.close()


async def test_ontology_extractor_disables_reasoning_drops_on_rejection_and_retries() -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    from omni_bi.harness.llm import ChatResponse, OpenAILLMClient, _unsupported_optional_params
    from omni_bi.ontology.extractor import extract_triples_from_text

    # 1) Mandatory-reasoning rejection drops BOTH extra_body and max_tokens together.
    class _ReasoningRejected(RuntimeError):
        body = {"error": {"message": "Reasoning is mandatory for this endpoint", "param": "reasoning"}}

    dropped = _unsupported_optional_params(
        _ReasoningRejected(),
        {"model": "x", "max_tokens": 1200, "extra_body": {"reasoning": {"enabled": False}}},
    )
    assert dropped == ["extra_body", "max_tokens"]

    # 2) OpenAILLMClient forwards max_tokens + extra_body and retries cleanly if rejected.
    seen_calls: list[dict[str, Any]] = []

    async def fake_create(**kwargs: Any) -> Any:
        seen_calls.append(dict(kwargs))
        if len(seen_calls) == 1:
            import openai

            raise openai.BadRequestError(
                "reasoning is unsupported",
                response=cast(
                    Any,
                    httpx.Response(
                        400,
                        request=httpx.Request("POST", "https://example.com/v1/chat/completions"),
                    ),
                ),
                body={"error": {"message": "reasoning is not supported", "param": "reasoning"}},
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"triples":[{"source":"A","source_type":"Subject","relation":"OWNS","target":"B","target_type":"Attribute","quote":"A owns B"}]}',
                        tool_calls=[],
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=30),
        )

    client = OpenAILLMClient("http://localhost:1/v1", "k", "m", "e")
    client._client = SimpleNamespace(  # type: ignore[assignment]
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )
    triples = await extract_triples_from_text("A owns B.", llm=client)
    assert len(triples) == 1
    assert seen_calls[0]["max_tokens"] == 1200
    assert seen_calls[0]["extra_body"] == {"reasoning": {"enabled": False}}
    assert "extra_body" not in seen_calls[1]
    assert "max_tokens" not in seen_calls[1]

    # 3) Empty content triggers exactly one retry; valid empty {"triples": []} does not retry.
    empty_attempts = 0

    def flaky_responder(_m: list[dict[str, Any]], _t: list[dict[str, Any]]) -> ChatResponse:
        nonlocal empty_attempts
        empty_attempts += 1
        if empty_attempts == 1:
            return ChatResponse(content="", completion_tokens=8192)
        return ChatResponse(
            content='{"triples":[{"source":"X","source_type":"Subject","relation":"RELATED_TO","target":"Y","target_type":"Attribute","quote":"X and Y"}]}'
        )

    recovered = await extract_triples_from_text(
        "X and Y.", llm=MockLLMClient(responder=flaky_responder, embedding_dim=TEST_DIM)
    )
    assert empty_attempts == 2 and len(recovered) == 1

    valid_empty_attempts = 0

    def empty_json_responder(_m: list[dict[str, Any]], _t: list[dict[str, Any]]) -> ChatResponse:
        nonlocal valid_empty_attempts
        valid_empty_attempts += 1
        return ChatResponse(content='{"triples": []}')

    none_found = await extract_triples_from_text(
        "No entities.", llm=MockLLMClient(responder=empty_json_responder, embedding_dim=TEST_DIM)
    )
    assert valid_empty_attempts == 1 and none_found == []
