"""LLM access: OpenAI-compatible client (Ollama/cloud), deterministic mock, hashing embedder.

`MockLLMClient` replays a script of turns. Tool arguments may contain placeholders resolved
from tool results already present in the conversation, so scripts can cite run-specific IDs:
``{{ds:<dataset name>}}``, ``{{doc:<title substring>}}``, ``{{viz:last}}``, ``{{dec:last}}``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

Message = dict[str, Any]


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
        expected_embedding_dim: int | None = None,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self.embedding_model = embedding_model
        self._expected_embedding_dim = expected_embedding_dim
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_seconds)

    async def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> ChatResponse:
        import openai

        kwargs: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        try:
            completion = await self._client.chat.completions.create(**kwargs)
        except openai.OpenAIError as exc:
            raise LLMError(f"model provider error: {type(exc).__name__}") from exc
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
            content=msg.content,
            tool_calls=calls,
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import openai

        try:
            result = await self._client.embeddings.create(model=self.embedding_model, input=texts)
        except openai.OpenAIError as exc:
            raise LLMError(f"embedding provider error: {type(exc).__name__}") from exc
        vectors = [list(item.embedding) for item in result.data]
        if self._expected_embedding_dim is not None:
            for vector in vectors:
                if len(vector) != self._expected_embedding_dim:
                    raise LLMError(
                        f"embedding model returned {len(vector)} dimensions; "
                        f"expected EMBEDDING_DIM={self._expected_embedding_dim}"
                    )
        return vectors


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
    ) -> None:
        self.script = list(script or [])
        self.responder = responder
        self.delay_ms = delay_ms
        self.embedder = HashingEmbedder(embedding_dim)
        self.calls: list[tuple[list[Message], list[dict[str, Any]]]] = []

    @classmethod
    def from_file(cls, path: Path, *, embedding_dim: int, delay_ms: int = 0) -> MockLLMClient:
        turns = [MockTurn.model_validate(t) for t in json.loads(path.read_text())]
        return cls(turns, embedding_dim=embedding_dim, delay_ms=delay_ms)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self.embedder.embed(texts)

    async def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> ChatResponse:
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
