"""Provider selection and OpenRouter requests through the real SDK with an offline transport."""

import json
from functools import partial

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from omni_bi.config import Settings
from omni_bi.harness.llm import (
    DEFAULT_CHAT_TEMPERATURE,
    STRUCTURED_TEMPERATURE,
    ChatResponse,
    LLMError,
    Message,
    chat_with_options,
    extract_json_object,
)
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
            assert body["encoding_format"] == "float"
            return httpx2.Response(
                200, json={"data": [{"index": 0, "embedding": embedding, "object": "embedding"}]}
            )

        assert request.url.path == "/api/v1/chat/completions"
        assert body["model"] == "openai/gpt-4.1-mini"
        assert body["messages"] == messages
        assert body["temperature"] == DEFAULT_CHAT_TEMPERATURE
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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"a": 1}', '{"a": 1}'),
        ('```json\n{"a": 1}\n```', '{"a": 1}'),
        ('```JSON\n{"a": 1}\n```', '{"a": 1}'),
        ('```\n{"a": 1}\n```', '{"a": 1}'),
        ('<think>Draft {"wrong": 0}</think>\n```json\n{"a": 1}\n```', '{"a": 1}'),
        ('Here is the JSON:\n{"a": 1}\nHope that helps.', '{"a": 1}'),
        ('Note {not json}: {"a": 1}', '{"a": 1}'),
        ('{"a": "code ```sql```"}', '{"a": "code ```sql```"}'),
        ('```json\n{"a": 1}', '{"a": 1}'),
        ('{"a": 1}\nNote: {2}', '{"a": 1}'),
        ('```json\n{"a": "code ```sql```"}\n```', '{"a": "code ```sql```"}'),
        ('```json\n{invalid}\n```\n```json\n{"a": 1}\n```', '{"a": 1}'),
        ('<reasoning>Draft {"wrong": 0}</reasoning>\n{"a": 1}', '{"a": 1}'),
        ('<thought>Draft {"wrong": 0}</thought>\n{"a": 1}', '{"a": 1}'),
        ('Draft {"wrong": 0}</think>\n{"a": 1}', '{"a": 1}'),
        ('Draft {"wrong": 0}</think>', ""),
        ('<think>Draft {"name": "Three Word Name"}', ""),
        ('<think>ok</think>\n<think>Draft {"a": 1}', ""),
        ('Draft:\n<think>{"a": 1}', ""),
        ('Draft:\n<reasoning>{"a": 1}', ""),
        ('Draft:\n<thought>{"a": 1}', ""),
        ('Draft {"wrong": 0}</think>\n<think>{"a": 1}', ""),
        ('{"a": 1}\n<think>wait {"a": 2}', ""),
        ('```json\n{"a": 1}\n```\n<think>{"b": 2}\n```', ""),
        ('{"a": "literal <think>"}', '{"a": "literal <think>"}'),
        ('{"a": "literal <think>x</think>"}', '{"a": "literal <think>x</think>"}'),
        ('<think>ok</think>\n{"a": "literal </think>"}', '{"a": "literal </think>"}'),
        ('Draft {"wrong": 0}</think>\n{"a": "literal <think>"}', '{"a": "literal <think>"}'),
        ('<think>ok</think>\n```json\n{"a": "literal </think>"}\n```', '{"a": "literal </think>"}'),
        ('<think>ok</think>\n```json\n{"a": "literal <think>"}\n```', '{"a": "literal <think>"}'),
        (
            '<think>outer <think>inner</think> {"a": 1}',
            "",
        ),
        (
            '<think>outer <think>inner</think> draft {"a": 1}</think>\n{"b": 2}',
            '{"b": 2}',
        ),
        (
            '<THINK>outer <think attr="1">inner</THINK> {"a": 1}</think>\n{"b": 2}',
            '{"b": 2}',
        ),
        (
            'Draft:\n<think>outer <reasoning>inner</reasoning> {"a": 1}',
            "",
        ),
        (
            'Draft:\n<think>{"a": 1}</reasoning>\n{"b": 2}',
            "",
        ),
        (
            '```json\n{"a": "<think>x</think>"}\n```',
            '{"a": "<think>x</think>"}',
        ),
        (
            '<think>ok</think>\n{"a": "<think>x</think>"}',
            '{"a": "<think>x</think>"}',
        ),
        (
            '<think>ok</think>\n```json\n{"a": "<think>x</think>"}\n```',
            '{"a": "<think>x</think>"}',
        ),
        (
            'Here is JSON:\n```json\n{"a": "literal </think>"}\n```',
            '{"a": "literal </think>"}',
        ),
        (
            'Here is JSON:\n{"a": "literal </think>"}',
            '{"a": "literal </think>"}',
        ),
        (
            'Here is JSON:\n{"a": "literal <think>"}',
            '{"a": "literal <think>"}',
        ),
        (
            '<think>ok</think>\n```json\n{"a": "code ```sql``` <think>x</think>"}\n```',
            '{"a": "code ```sql``` <think>x</think>"}',
        ),
        (
            '<think>ok</think>\n```json\n{"a": "code ```sql``` <think>"}\n```',
            '{"a": "code ```sql``` <think>"}',
        ),
        (
            '<think>ok</think>\n```json\n{"a": "code ```sql``` </think>"}\n```',
            '{"a": "code ```sql``` </think>"}',
        ),
        ('<think/>{"a": 1}', '{"a": 1}'),
        ("not json", "not json"),
        ("", ""),
    ],
)
def test_extract_json_object_handles_fences_think_and_prose(raw: str, expected: str) -> None:
    assert extract_json_object(raw) == expected


async def test_openrouter_retries_without_unsupported_optional_params(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, object]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "response_format" in body:
            return httpx2.Response(
                404,
                json={
                    "error": {"message": "No endpoints found that support the provided parameters"}
                },
            )
        if "temperature" in body:
            return httpx2.Response(
                400,
                json={
                    "error": {"message": "Unsupported parameter: 'temperature' is not supported"}
                },
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        reply = await chat_with_options(
            llm,
            [{"role": "user", "content": "Reply in JSON"}],
            [],
            temperature=STRUCTURED_TEMPERATURE,
            response_format={"type": "json_object"},
        )
    assert reply.content == '{"ok": true}'
    assert len(seen) == 3
    assert "response_format" in seen[0] and seen[0]["temperature"] == STRUCTURED_TEMPERATURE
    assert "response_format" not in seen[1] and seen[1]["temperature"] == STRUCTURED_TEMPERATURE
    assert "response_format" not in seen[2] and "temperature" not in seen[2]


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, {"error": {"message": "This model's maximum context length is 8192 tokens."}}),
        (404, {"error": {"message": "Model not found"}}),
        (404, {"error": {"message": "No endpoints found for google/missing:free."}}),
        (404, {"error": {"message": "No endpoints found that support tool use"}}),
        (404, {"error": {"message": "No endpoints found matching your data policy"}}),
        (400, {"error": {"message": "Invalid parameter: 'max_tokens' exceeds limit"}}),
        (400, {"error": {"message": "Unknown parameter: 'tool_choice'"}}),
        (
            400,
            {
                "error": {
                    "message": "Invalid value referencing temperature",
                    "param": "messages",
                }
            },
        ),
    ],
)
async def test_openrouter_does_not_retry_unrelated_errors(
    openrouter_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: dict[str, object],
) -> None:
    attempts = 0

    def handle(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        return httpx2.Response(status, json=body)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        with pytest.raises(LLMError, match="model provider error"):
            await chat_with_options(
                llm,
                [{"role": "user", "content": "Reply in JSON"}],
                [],
                temperature=STRUCTURED_TEMPERATURE,
                response_format={"type": "json_object"},
            )
    assert attempts == 1


async def test_openrouter_retries_using_metadata_raw_and_param_fields(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, object]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "response_format" in body:
            return httpx2.Response(
                400,
                json={
                    "error": {
                        "message": "Provider returned error",
                        "code": 400,
                        "metadata": {"raw": "JSON mode is not enabled for this model"},
                    }
                },
            )
        if "temperature" in body:
            return httpx2.Response(
                400,
                json={
                    "error": {
                        "message": "Only default temperature (1) is allowed",
                        "param": "temperature",
                    }
                },
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        reply = await chat_with_options(
            llm,
            [{"role": "user", "content": "Reply in JSON"}],
            [],
            temperature=STRUCTURED_TEMPERATURE,
            response_format={"type": "json_object"},
        )
    assert reply.content == '{"ok": true}'
    assert len(seen) == 3
    assert "response_format" in seen[0] and "temperature" in seen[0]
    assert "response_format" not in seen[1] and "temperature" in seen[1]
    assert "response_format" not in seen[2] and "temperature" not in seen[2]


async def test_openrouter_retries_when_endpoint_rejects_named_param(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, object]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "response_format" in body:
            return httpx2.Response(
                404,
                json={"error": {"message": "No endpoints found that support response_format"}},
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        reply = await chat_with_options(
            llm,
            [{"role": "user", "content": "Reply in JSON"}],
            [],
            temperature=STRUCTURED_TEMPERATURE,
            response_format={"type": "json_object"},
        )
    assert reply.content == '{"ok": true}'
    assert len(seen) == 2
    assert "response_format" not in seen[1] and seen[1]["temperature"] == STRUCTURED_TEMPERATURE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<think>Check totals.</think>\n\nRevenue grew 12%.", "Revenue grew 12%."),
        (
            "  <think>step 1</think>\n<reasoning>step 2</reasoning>\n"
            "<thought>step 3</thought>\nFinal answer.",
            "Final answer.",
        ),
        (
            "Use <think>notes</think> as a literal example tag.",
            "Use <think>notes</think> as a literal example tag.",
        ),
        (
            "<think>plan</think>\nUse <thought>tags</thought> carefully.",
            "Use <thought>tags</thought> carefully.",
        ),
        ("<think>unclosed reasoning\nFinal answer.", "<think>unclosed reasoning\nFinal answer."),
        (
            "<think>mismatched</reasoning>\nFinal answer.",
            "<think>mismatched</reasoning>\nFinal answer.",
        ),
        (
            "<think>outer <think>inner</think> tail</think>\nFinal answer.",
            "Final answer.",
        ),
        (
            "<think>outer <think>inner</think> tail",
            "<think>outer <think>inner</think> tail",
        ),
        (
            "<think>step 1</think><think>unclosed\nFinal answer.",
            "<think>unclosed\nFinal answer.",
        ),
        ("<think>only reasoning</think>", None),
        ("<think>a</think>   \n", None),
        ("<thinking>keep</thinking>\nFinal answer.", "<thinking>keep</thinking>\nFinal answer."),
        ("", ""),
    ],
)
async def test_openrouter_strips_leading_closed_reasoning_blocks(
    openrouter_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    raw: str,
    expected: str | None,
) -> None:
    def handle(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"choices": [{"message": {"content": raw}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        reply = await llm.chat([{"role": "user", "content": "hi"}], [])
    assert reply.content == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<think>Check available datasets first.</think>", None),
        (
            "<think>Plan step.</think>\nI will inspect sources first.",
            "I will inspect sources first.",
        ),
    ],
)
async def test_openrouter_strips_leading_reasoning_with_tool_calls(
    openrouter_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    raw: str,
    expected: str | None,
) -> None:
    message = assistant_message(raw, [{"id": "call_1", "name": "list_sources", "arguments": "{}"}])

    def handle(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"choices": [{"message": message}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        reply = await llm.chat([{"role": "user", "content": "hi"}], [])
    assert reply.content == expected
    assert [(c.id, c.name, c.arguments) for c in reply.tool_calls] == [
        ("call_1", "list_sources", "{}")
    ]


async def test_chat_with_options_supports_two_arg_client_protocol() -> None:
    class TwoArgClient:
        model = "two-arg"

        async def chat(
            self, messages: list[Message], tools: list[dict[str, object]]
        ) -> ChatResponse:
            return ChatResponse(content="ok")

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] for _ in texts]

    reply = await chat_with_options(
        TwoArgClient(),
        [{"role": "user", "content": "hi"}],
        [],
        temperature=0.0,
        response_format={"type": "json_object"},
    )
    assert reply.content == "ok"


async def test_openrouter_chat_with_separate_ollama_embeddings(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    openrouter_settings.embedding_base_url = "http://localhost:11434/v1"
    openrouter_settings.embedding_model = "nomic-embed-text"
    openrouter_settings.embedding_dim = 768
    embedding = [0.25] * 768
    seen: list[tuple[str, str, str, dict[str, object]]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append((request.url.host, request.url.path, request.headers["Authorization"], body))
        if request.url.path.endswith("/embeddings"):
            return httpx2.Response(
                200, json={"data": [{"index": 0, "embedding": embedding, "object": "embedding"}]}
            )
        return httpx2.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        assert (await llm.chat([{"role": "user", "content": "hi"}], [])).content == "ok"
        assert await llm.embed(["sample text"]) == [embedding]

    assert seen[0][:3] == ("openrouter.ai", "/api/v1/chat/completions", "Bearer test-key")
    assert seen[1][:3] == ("localhost", "/v1/embeddings", "Bearer ollama")
    assert seen[1][3]["model"] == "nomic-embed-text"
    assert seen[1][3]["encoding_format"] == "float"


async def test_separate_embedding_endpoint_uses_explicit_key_and_checks_dim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        llm_base_url="http://localhost:11434/v1",
        llm_api_key="chat-key",
        llm_model="qwen2.5:3b",
        embedding_base_url="https://embed.example.com/v1",
        embedding_api_key=SecretStr("embed-secret"),
        embedding_model="custom-embed",
        embedding_dim=768,
    )
    seen_auth: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen_auth.append(request.headers["Authorization"])
        return httpx2.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 512}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(settings)
        with pytest.raises(LLMError, match="returned 512 dimensions; expected EMBEDDING_DIM=768"):
            await llm.embed(["sample text"])
    assert seen_auth == ["Bearer embed-secret"]


async def test_same_origin_embedding_base_url_reuses_chat_key(
    openrouter_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    openrouter_settings.embedding_base_url = "https://openrouter.ai/api/v1/"
    seen_auth: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen_auth.append(request.headers["Authorization"])
        return httpx2.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 1536}]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        await llm.embed(["sample text"])
    assert seen_auth == ["Bearer test-key"]


@pytest.mark.parametrize(
    ("body", "expected_substrings", "forbidden"),
    [
        (
            {"message": "HTTP 400: DEGRADED function cannot be invoked", "code": 400},
            ["BadRequestError (HTTP 400)", "DEGRADED function cannot be invoked"],
            None,
        ),
        (
            {"error": {"message": "Bad key sk-1234567890abcdef"}},
            ["BadRequestError (HTTP 400)", "[redacted-key]"],
            "sk-1234567890abcdef",
        ),
    ],
)
async def test_embedding_error_includes_redacted_status_and_detail(
    openrouter_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, object],
    expected_substrings: list[str],
    forbidden: str | None,
) -> None:
    def handle(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json=body)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handle)) as client:
        monkeypatch.setattr("openai.AsyncOpenAI", partial(AsyncOpenAI, http_client=client))
        llm = build_llm(openrouter_settings)
        with pytest.raises(LLMError) as exc_info:
            await llm.embed(["sample text"])
    message = str(exc_info.value)
    for part in expected_substrings:
        assert part in message
    if forbidden is not None:
        assert forbidden not in message
