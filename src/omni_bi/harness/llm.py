"""LLM access: OpenAI-compatible client (Ollama/cloud), deterministic mock, hashing embedder.

`MockLLMClient` replays a script of turns. Tool arguments may contain placeholders resolved
from tool results already present in the conversation, so scripts can cite run-specific IDs:
``{{ds:<dataset name>}}``, ``{{doc:<title substring>}}``, ``{{viz:last}}``, ``{{dec:last}}``.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from omni_bi.redact import redact_text

log = logging.getLogger(__name__)
Message = dict[str, Any]
DEFAULT_CHAT_TEMPERATURE = 0.2
STRUCTURED_TEMPERATURE = 0.1
ModelTier = Literal["primary", "fast"]
_OPEN_TAG_PATTERN = r"<(think|reasoning|thought)(?=[\s>])[^>]*(?<!/)>"
_TAG_PATTERN = rf"{_OPEN_TAG_PATTERN}|</(think|reasoning|thought)\s*>"
_REASONING_TAG_RE = re.compile(_TAG_PATTERN, re.IGNORECASE)
_LEADING_OPEN_THINK_RE = re.compile(rf"\s*{_OPEN_TAG_PATTERN}", re.IGNORECASE)
_TAG_OR_BRACE_RE = re.compile(rf"{_TAG_PATTERN}|\{{", re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
_REJECTION_HINTS = (
    "unsupported",
    "not support",
    "not allowed",
    "not accepted",
    "not enabled",
    "does not support",
    "does not accept",
    "unknown parameter",
    "unrecognized",
    "extra inputs",
    "extra field",
    "invalid",
    "only support",
    "only default",
    "only the default",
    "cannot be set",
    "must be 1",
    "no longer supported",
    "no endpoints found",
)
_RESPONSE_FORMAT_TERMS = (
    "response_format",
    "json_object",
    "json_schema",
    "json mode",
    "structured output",
    "structured_output",
)
_GENERIC_PARAM_ENDPOINT_RE = re.compile(r"no endpoints found.*(?:provided|requested)\s+parameters")


def _is_json_dict(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except json.JSONDecodeError:
        return False


def _find_matching_reasoning_end(text: str, pos: int, tag: str) -> int | None:
    """Return the index after the closing tag matching an already-opened `tag`."""
    depth = 1
    while (match := _REASONING_TAG_RE.search(text, pos)) is not None:
        if match.group(1) and match.group(1).lower() == tag:
            depth += 1
        elif match.group(2) and match.group(2).lower() == tag:
            depth -= 1
            if depth == 0:
                return match.end()
        pos = match.end()
    return None


def _strip_leading_reasoning(content: str | None) -> str | None:
    """Strip leading closed reasoning tag blocks from assistant content."""
    if not content:
        return content
    pos = 0
    stripped = False
    while (match := _LEADING_OPEN_THINK_RE.match(content, pos)) is not None:
        end = _find_matching_reasoning_end(content, match.end(), match.group(1).lower())
        if end is None:
            break
        pos = end
        stripped = True
    if not stripped:
        return content
    return content[pos:].lstrip() or None


def _strip_reasoning_outside_json(text: str) -> str | None:
    """Strip closed reasoning blocks and discard text before stray closing tags.

    Valid JSON objects encountered outside reasoning blocks are copied verbatim so literal
    reasoning tags inside JSON strings are neither stripped nor treated as unclosed.
    Returns None if an unclosed opening reasoning tag remains.
    """
    decoder = json.JSONDecoder()
    parts: list[str] = []
    pos = 0
    while (match := _TAG_OR_BRACE_RE.search(text, pos)) is not None:
        if match.group(0) == "{":
            try:
                obj, end = decoder.raw_decode(text, match.start())
            except json.JSONDecodeError:
                parts.append(text[pos : match.start() + 1])
                pos = match.start() + 1
                continue
            if isinstance(obj, dict):
                parts.append(text[pos:end])
                pos = end
                continue
            parts.append(text[pos : match.start() + 1])
            pos = match.start() + 1
        elif match.group(1) is not None:
            end = _find_matching_reasoning_end(text, match.end(), match.group(1).lower())
            if end is None:
                return None
            parts.append(text[pos : match.start()])
            pos = end
        else:
            # Stray closing tag without matching opener: discard preceding draft text.
            parts.clear()
            pos = match.end()
    parts.append(text[pos:])
    return "".join(parts).strip()


def extract_json_object(text: str) -> str:
    """Extract a JSON object from raw text, reasoning tags, markdown fences, or prose."""
    raw = text.strip()
    if raw.startswith("{") and raw.endswith("}") and _is_json_dict(raw):
        return raw
    if _REASONING_TAG_RE.search(text):
        cleaned = _strip_reasoning_outside_json(text)
        if cleaned is None:
            return ""
    else:
        cleaned = raw
    if cleaned.startswith("{") and cleaned.endswith("}") and _is_json_dict(cleaned):
        return cleaned
    fenced = [m.group(1).strip() for m in _FENCE_RE.finditer(cleaned)]
    for block in fenced:
        if block.startswith("{") and _is_json_dict(block):
            return block
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            obj, end = decoder.raw_decode(cleaned, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return cleaned[match.start() : end]
    for block in fenced:
        if block.startswith("{"):
            return block
    return fenced[0] if fenced else cleaned


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return scheme, parts.hostname, port


def _embedding_error_message(exc: Exception) -> str:
    """Summarize an embedding provider error with redacted status and detail."""
    parts: list[str] = []
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        inner = error if isinstance(error, dict) else body
        if isinstance(inner.get("message"), str) and inner["message"].strip():
            parts.append(inner["message"])
        metadata = inner.get("metadata")
        if isinstance(metadata, dict) and isinstance(metadata.get("raw"), str):
            parts.append(metadata["raw"])
    detail = redact_text(" — ".join(parts) if parts else str(exc), 300)
    status = getattr(exc, "status_code", None)
    label = f"{type(exc).__name__} (HTTP {status})" if status is not None else type(exc).__name__
    return (
        f"embedding provider error: {label}: {detail}"
        if detail
        else f"embedding provider error: {label}"
    )


def _error_details(exc: Exception) -> tuple[str, str | None]:
    """Collect error text (including OpenRouter `metadata.raw`) and explicit `param` field."""
    parts = [str(exc)]
    param: str | None = None
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        inner = error if isinstance(error, dict) else body
        if isinstance(inner.get("message"), str):
            parts.append(inner["message"])
        if isinstance(inner.get("param"), str):
            param = inner["param"].strip().lower() or None
        metadata = inner.get("metadata")
        if isinstance(metadata, dict) and isinstance(metadata.get("raw"), str):
            parts.append(metadata["raw"])
    return " ".join(parts).lower(), param


def _unsupported_optional_params(exc: Exception, kwargs: dict[str, Any]) -> list[str]:
    """Return optional decoding params rejected by a provider error message."""
    msg, param = _error_details(exc)
    if param is not None:
        if param in ("response_format", "temperature", "max_tokens") and param in kwargs:
            return [param]
        if param in ("reasoning", "extra_body") and "extra_body" in kwargs:
            return [k for k in ("extra_body", "max_tokens") if k in kwargs]
        return []
    drop: list[str] = []
    if any(hint in msg for hint in _REJECTION_HINTS):
        if "extra_body" in kwargs and ("reasoning" in msg or "extra_body" in msg):
            drop.append("extra_body")
            if "max_tokens" in kwargs:
                drop.append("max_tokens")
        if "max_tokens" in kwargs and "max_tokens" in msg and "max_tokens" not in drop:
            drop.append("max_tokens")
        if "response_format" in kwargs and any(term in msg for term in _RESPONSE_FORMAT_TERMS):
            drop.append("response_format")
        if "temperature" in kwargs and "temperature" in msg:
            drop.append("temperature")
    if not drop and _GENERIC_PARAM_ENDPOINT_RE.search(msg):
        if "extra_body" in kwargs:
            drop.append("extra_body")
            if "max_tokens" in kwargs:
                drop.append("max_tokens")
        elif "response_format" in kwargs:
            drop.append("response_format")
        elif "temperature" in kwargs:
            drop.append("temperature")
        elif "max_tokens" in kwargs:
            drop.append("max_tokens")
    return drop


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: str


class ChatResponse(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMError(RuntimeError):
    """The model provider failed or returned an unusable response."""


class LLMClient(Protocol):
    model: str

    async def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> ChatResponse: ...
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


_TOKEN_RE = re.compile(r"[a-z0-9]+")


class HashingEmbedder:
    """Deterministic offline embedding: hashed, lightly stemmed bag of words, L2-normalized."""

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in _TOKEN_RE.findall(text.lower()):
            stem = token[:-1] if len(token) > 3 and token.endswith("s") else token
            bucket = int.from_bytes(hashlib.blake2b(stem.encode(), digest_size=4).digest(), "big")
            vec[bucket % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class OpenAILLMClient:
    """Chat + embeddings over any OpenAI-compatible endpoint (Ollama, OpenAI, OpenRouter...)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        embedding_model: str,
        timeout_seconds: float = 120.0,
        *,
        embedding_base_url: str | None = None,
        embedding_api_key: str | None = None,
        expected_embedding_dim: int | None = None,
        temperature: float | None = DEFAULT_CHAT_TEMPERATURE,
        fast_model: str | None = None,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self.fast_model = (fast_model or model).strip() or model
        self.embedding_model = embedding_model
        self._expected_embedding_dim = expected_embedding_dim
        self._default_temperature = temperature
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_seconds)
        embed_url = (embedding_base_url or "").strip() or None
        embed_key = (embedding_api_key or "").strip() or None
        target_url = embed_url or base_url
        if embed_key is not None:
            target_key = embed_key
        elif embed_url is None or _origin(embed_url) == _origin(base_url):
            target_key = api_key
        else:
            target_key = "ollama"
        if target_url.rstrip("/") != base_url.rstrip("/") or target_key != api_key:
            self._embed_client = AsyncOpenAI(
                base_url=target_url, api_key=target_key, timeout=timeout_seconds
            )
        else:
            self._embed_client = self._client

    def model_for_tier(self, tier: ModelTier = "primary") -> str:
        """Select the configured primary or fast model name for a completion tier."""
        return self.fast_model if tier == "fast" else self.model

    async def chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        response_format: dict[str, Any] | None = None,
        tier: ModelTier = "primary",
        max_tokens: int | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> ChatResponse:
        import openai

        kwargs: dict[str, Any] = {"model": self.model_for_tier(tier), "messages": messages}
        temp = self._default_temperature if temperature is None else temperature
        if temp is not None:
            kwargs["temperature"] = temp
        if response_format is not None:
            kwargs["response_format"] = response_format
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if extra_body is not None:
            kwargs["extra_body"] = dict(extra_body)
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        completion = await self._create_completion(openai, kwargs)
        if not completion.choices:
            raise LLMError("model returned no choices")
        msg = completion.choices[0].message
        calls = [
            ToolCall(id=c.id, name=c.function.name, arguments=c.function.arguments or "{}")
            for c in (msg.tool_calls or [])
            if c.type == "function"
        ]
        usage = completion.usage
        return ChatResponse(
            content=_strip_leading_reasoning(msg.content),
            tool_calls=calls,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
        )

    async def _create_completion(self, openai: Any, kwargs: dict[str, Any]) -> Any:
        while True:
            try:
                return await self._client.chat.completions.create(**kwargs)
            except (
                openai.BadRequestError,
                openai.UnprocessableEntityError,
                openai.NotFoundError,
            ) as exc:
                drop = _unsupported_optional_params(exc, kwargs)
                if not drop:
                    raise LLMError(f"model provider error: {type(exc).__name__}") from exc
                for key in drop:
                    kwargs.pop(key, None)
                log.info("Retrying chat without unsupported parameter(s): %s", ", ".join(drop))
            except openai.OpenAIError as exc:
                raise LLMError(f"model provider error: {type(exc).__name__}") from exc

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import openai

        try:
            result = await self._embed_client.embeddings.create(
                model=self.embedding_model, input=texts, encoding_format="float"
            )
        except openai.OpenAIError as exc:
            raise LLMError(_embedding_error_message(exc)) from exc
        vectors = [list(item.embedding) for item in result.data]
        if self._expected_embedding_dim is not None:
            for vector in vectors:
                if len(vector) != self._expected_embedding_dim:
                    raise LLMError(
                        f"embedding model returned {len(vector)} dimensions; "
                        f"expected EMBEDDING_DIM={self._expected_embedding_dim}"
                    )
        return vectors


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _accepts_tier(fn: Any) -> bool:
    return _accepts_kwarg(fn, "tier")


async def chat_with_options(
    llm: LLMClient,
    messages: list[Message],
    tools: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    response_format: dict[str, Any] | None = None,
    tier: ModelTier = "primary",
    max_tokens: int | None = None,
    extra_body: dict[str, Any] | None = None,
) -> ChatResponse:
    """Call `llm.chat`, forwarding optional decoding hints and model tier when supported."""
    if isinstance(llm, OpenAILLMClient):
        call_kwargs: dict[str, Any] = {
            "temperature": temperature,
            "response_format": response_format,
        }
        if _accepts_tier(llm.chat):
            call_kwargs["tier"] = tier
        if max_tokens is not None and _accepts_kwarg(llm.chat, "max_tokens"):
            call_kwargs["max_tokens"] = max_tokens
        if extra_body is not None and _accepts_kwarg(llm.chat, "extra_body"):
            call_kwargs["extra_body"] = extra_body
        return await llm.chat(messages, tools, **call_kwargs)
    if isinstance(llm, MockLLMClient) and _accepts_tier(llm.chat):
        return await llm.chat(messages, tools, tier=tier)
    return await llm.chat(messages, tools)


class MockTurn(BaseModel):
    content: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    delay_ms: int = 0
    raise_error: str | None = None


Responder = Callable[[list[Message], list[dict[str, Any]]], ChatResponse]
_PLACEHOLDER_RE = re.compile(r"\{\{(ds|doc|viz|dec):([^}]*)\}\}")


class MockLLMClient:
    """Deterministic offline model used by tests, CI, and the demo mode (`LLM_PROVIDER=mock`)."""

    model = "mock"

    def __init__(
        self,
        script: list[MockTurn] | None = None,
        *,
        responder: Responder | None = None,
        embedding_dim: int = 768,
        delay_ms: int = 0,
        model: str = "mock",
        fast_model: str | None = None,
    ) -> None:
        self.model = model
        self.fast_model = (fast_model or model).strip() or model
        self.script = list(script or [])
        self.responder = responder
        self.delay_ms = delay_ms
        self.embedder = HashingEmbedder(embedding_dim)
        self.calls: list[tuple[list[Message], list[dict[str, Any]]]] = []
        self.recorded_tiers: list[tuple[ModelTier, str]] = []

    def model_for_tier(self, tier: ModelTier = "primary") -> str:
        return self.fast_model if tier == "fast" else self.model

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        embedding_dim: int,
        delay_ms: int = 0,
        model: str = "mock",
        fast_model: str | None = None,
    ) -> MockLLMClient:
        turns = [MockTurn.model_validate(t) for t in json.loads(path.read_text())]
        return cls(
            turns,
            embedding_dim=embedding_dim,
            delay_ms=delay_ms,
            model=model,
            fast_model=fast_model,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embedder.embed(texts)

    async def chat(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
    ) -> ChatResponse:
        self.recorded_tiers.append((tier, self.model_for_tier(tier)))
        self.calls.append((json.loads(json.dumps(messages, default=str)), tools))
        if self.responder is not None:
            return self.responder(messages, tools)
        turn = self.script.pop(0) if self.script else MockTurn(content="No further steps scripted.")
        if delay := (turn.delay_ms or self.delay_ms):
            await asyncio.sleep(delay / 1000)
        if turn.raise_error:
            raise LLMError(turn.raise_error)
        calls = [
            ToolCall(
                id=f"call_{len(self.calls)}_{i}",
                name=c["name"],
                arguments=self._resolve(json.dumps(c.get("arguments", {})), messages),
            )
            for i, c in enumerate(turn.tool_calls)
        ]
        prompt_tokens = len(json.dumps(messages, default=str)) // 4
        completion_tokens = (
            len(turn.content or "") + sum(len(c.arguments) for c in calls)
        ) // 4 + 1
        return ChatResponse(
            content=self._resolve(turn.content, messages) if turn.content else None,
            tool_calls=calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    @staticmethod
    def _resolve(text: str, messages: list[Message]) -> str:
        results = [
            json.loads(m["content"])
            for m in messages
            if m.get("role") == "tool" and str(m.get("content", "")).startswith("{")
        ]

        def lookup(match: re.Match[str]) -> str:
            kind, key = match.group(1), match.group(2)
            for result in reversed(results):
                found = _find(kind, key, result)
                if found:
                    return found
            return f"{kind}_unresolved"

        return _PLACEHOLDER_RE.sub(lookup, text)


def _find(kind: str, key: str, result: dict[str, Any]) -> str | None:
    data = result.get("data") or {}
    if kind == "ds":
        for ds in data.get("datasets", []) if isinstance(data, dict) else []:
            if ds.get("name") == key:
                return str(ds["id"])
    if kind == "doc":
        hits = data.get("hits", []) if isinstance(data, dict) else []
        if isinstance(data, dict) and "doc_id" in data:
            hits = [*hits, {"doc_id": data["doc_id"], "title": data.get("title", "")}]
        for hit in hits:
            if key.lower() in str(hit.get("title", "")).lower():
                return str(hit["doc_id"])
    if kind == "viz" and result.get("view_id"):
        return str(result["view_id"])
    if kind == "dec" and result.get("decision_id"):
        return str(result["decision_id"])
    return None
