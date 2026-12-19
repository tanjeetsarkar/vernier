"""Provider selection and OpenRouter requests through the real SDK with an offline transport."""

import json
from functools import partial

import httpx2
import pytest
from openai import AsyncOpenAI

from omni_bi.config import Settings
from omni_bi.harness.llm import LLMError, Message
from omni_bi.harness.prompts import assistant_message, tool_message
from omni_bi.plugins.protocols import ToolResult
from omni_bi.services import build_llm


@pytest.fixture
def openrouter_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        llm_base_url="http://localhost:11434/v1",
        llm_api_key="test-key",
        llm_model="openai/gpt-4.1-mini",
        embedding_model="openai/text-embedding-3-small",
        embedding_dim=1536,
    )


async def test_openrouter_tool_round_trip_and_embeddings(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[Message] = [{"role": "user", "content": "List sources"}]
    tools = [{"type": "function", "function": {"name": "list_sources"}}]
    embedding = [0.5] * 1536

    def handle(request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "openrouter.ai"
        assert request.url.scheme == "https"
        assert request.headers["Authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        if request.url.path == "/api/v1/embeddings":
            assert body["model"] == "openai/text-embedding-3-small"
            assert body["input"] == ["sample text"]
            return httpx2.Response(
                200, json={"data": [{"index": 0, "embedding": embedding, "object": "embedding"}]}
            )

        assert request.url.path == "/api/v1/chat/completions"
        assert body["model"] == "openai/gpt-4.1-mini"
        assert body["messages"] == messages
        assert body["tools"] == tools
        assert body["tool_choice"] == "auto"
        message: Message = {"role": "assistant", "content": "One source."}
        if len(messages) == 1:
            message = assistant_message(
                None, [{"id": "call_1", "name": "list_sources", "arguments": "{}"}]
            )
        return httpx2.Response(
            200,
            json={
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            },
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        response = await llm.chat(messages, tools)
        assert response.total_tokens == 25
        (call,) = response.tool_calls
        assert (call.id, call.name, call.arguments) == ("call_1", "list_sources", "{}")

        messages.extend(
            [
                assistant_message(response.content, [call.model_dump()]),
                tool_message(call.id, call.name, ToolResult(ok=True, data=["sales"])),
            ]
        )
        assert (await llm.chat(messages, tools)).content == "One source."
        assert await llm.embed(["sample text"]) == [embedding]


async def test_openrouter_reports_embedding_dimension_mismatch(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handle(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": [{"index": 0, "embedding": [0.5] * 768}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        with pytest.raises(LLMError, match="returned 768 dimensions; expected EMBEDDING_DIM=1536"):
            await llm.embed(["sample text"])


@pytest.mark.parametrize("api_key", ["   ", "ollama"])
def test_openrouter_requires_api_key(openrouter_settings: Settings, api_key: str) -> None:
    openrouter_settings.llm_api_key = api_key
    with pytest.raises(ValueError, match="requires an OpenRouter API key in LLM_API_KEY"):
        build_llm(openrouter_settings)
