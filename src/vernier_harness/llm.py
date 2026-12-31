"""Lightweight LLM client protocol, OpenAI-compatible client, and scripted mock for Harness."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from vernier_harness.config import HarnessSettings

log = logging.getLogger(__name__)

ModelTier = Literal["primary", "fast"]
_TRANSIENT_404_HINTS = (
    "provider returned error",
    "temporarily unavailable",
    "overloaded",
    "no endpoints found",
)
_REJECTION_HINTS = (
    "unsupported",
    "not support",
    "not allowed",
    "not accepted",
    "does not support",
    "does not accept",
    "unknown parameter",
    "unrecognized",
    "invalid",
    "only support",
    "only default",
    "must be 1",
    "no endpoints found",
)


def _format_provider_error(exc: Exception) -> tuple[str, str, str | None]:
    """Return (display_message, lowercase_combined, explicit_param) including OpenRouter metadata."""
    parts: list[str] = []
    param: str | None = None
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error")
        inner = error if isinstance(error, dict) else body
        msg = inner.get("message")
        if isinstance(msg, str) and msg.strip():
            parts.append(msg.strip())
        raw_param = inner.get("param")
        if isinstance(raw_param, str) and raw_param.strip():
            param = raw_param.strip().lower()
        metadata = inner.get("metadata")
        if isinstance(metadata, dict):
            provider = metadata.get("provider_name")
            if isinstance(provider, str) and provider.strip():
                parts.append(f"provider={provider.strip()}")
            raw = metadata.get("raw")
            if isinstance(raw, str) and raw.strip():
                parts.append(raw.strip())
    detail = " — ".join(parts) if parts else str(exc)
    status = getattr(exc, "status_code", None)
    label = f"{type(exc).__name__} (HTTP {status})" if status is not None else type(exc).__name__
    display = f"{label}: {detail}" if detail else label
    return display[:500], f"{exc} {detail}".lower(), param


def _should_drop_temperature(lower_msg: str, param: str | None, kwargs: dict[str, Any]) -> bool:
    if "temperature" not in kwargs:
        return False
    if param is not None:
        return param == "temperature"
    return "temperature" in lower_msg and any(hint in lower_msg for hint in _REJECTION_HINTS)


def _is_transient_provider_404(exc: Exception, lower_msg: str) -> bool:
    return getattr(exc, "status_code", None) == 404 and any(
        hint in lower_msg for hint in _TRANSIENT_404_HINTS
    )


class HarnessToolCall(BaseModel):
    id: str
    name: str
    arguments: str = "{}"


class HarnessLLMResponse(BaseModel):
    content: str | None = None
    tool_calls: list[HarnessToolCall] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    estimated_cost_usd: float = 0.0
    resolved_model_id: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class HarnessLLMError(RuntimeError):
    """Raised when the configured LLM provider fails or returns invalid output."""


class HarnessLLMClient(Protocol):
    model: str
    fast_model: str

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
        temperature: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> HarnessLLMResponse: ...


class OpenAIHarnessLLM:
    """Thin AsyncOpenAI wrapper supporting dual-model (`primary` / `fast`) routing."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        fast_model: str | None = None,
        timeout_seconds: float = 120.0,
        max_transient_retries: int = 2,
        retry_base_delay_seconds: float = 0.75,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self.fast_model = (fast_model or "").strip() or model
        self._max_transient_retries = max(0, max_transient_retries)
        self._retry_base_delay = max(0.0, retry_base_delay_seconds)
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_seconds)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
        temperature: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> HarnessLLMResponse:
        chosen = self.fast_model if tier == "fast" else self.model
        kwargs: dict[str, Any] = {
            "model": chosen,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        client = (
            self._client.with_options(timeout=timeout_seconds)
            if timeout_seconds is not None and timeout_seconds > 0
            else self._client
        )
        retries_used = 0
        dropped_temp = False
        while True:
            try:
                resp = await client.chat.completions.create(**kwargs)
                break
            except Exception as exc:
                display, lower_msg, param = _format_provider_error(exc)
                if not dropped_temp and _should_drop_temperature(lower_msg, param, kwargs):
                    kwargs.pop("temperature", None)
                    dropped_temp = True
                    log.info("Retrying chat without unsupported temperature parameter (%s)", display)
                    continue
                if (
                    retries_used < self._max_transient_retries
                    and _is_transient_provider_404(exc, lower_msg)
                ):
                    retries_used += 1
                    delay = self._retry_base_delay * (2 ** (retries_used - 1))
                    log.warning(
                        "Transient provider 404 (%s); retrying (%d/%d) in %.2fs",
                        display,
                        retries_used,
                        self._max_transient_retries,
                        delay,
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    continue
                raise HarnessLLMError(display) from exc
        if not resp.choices:
            raise HarnessLLMError("LLM returned zero choices")
        msg = resp.choices[0].message
        calls: list[HarnessToolCall] = []
        for tc in msg.tool_calls or []:
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            calls.append(
                HarnessToolCall(
                    id=tc.id or f"call_{uuid.uuid4().hex[:12]}",
                    name=fn.name,
                    arguments=fn.arguments or "{}",
                )
            )
        usage = resp.usage
        return HarnessLLMResponse(
            content=msg.content,
            tool_calls=calls,
            prompt_tokens=int(usage.prompt_tokens) if usage else 0,
            completion_tokens=int(usage.completion_tokens) if usage else 0,
        )


class MockTurn(BaseModel):
    content: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class MockHarnessLLM:
    """Deterministic scripted LLM client for offline and crash-resume tests."""

    def __init__(self, script: list[MockTurn] | None = None, *, model: str = "mock") -> None:
        self.model = model
        self.fast_model = model
        self._script = list(script or [])
        self.call_count = 0
        self.seen_messages: list[list[dict[str, Any]]] = []

    @classmethod
    def from_file(cls, path: Path) -> MockHarnessLLM:
        raw = json.loads(path.read_text(encoding="utf-8"))
        turns = [MockTurn.model_validate(item) for item in raw]
        return cls(turns)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
        temperature: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> HarnessLLMResponse:
        del tools, tier, temperature, timeout_seconds
        self.seen_messages.append([dict(m) for m in messages])
        idx = self.call_count
        self.call_count += 1
        if idx >= len(self._script):
            return HarnessLLMResponse(
                content="Completed analysis with available workspace evidence.",
                prompt_tokens=40,
                completion_tokens=15,
            )
        turn = self._script[idx]
        calls: list[HarnessToolCall] = []
        for raw in turn.tool_calls:
            args = raw.get("arguments", {})
            args_str = args if isinstance(args, str) else json.dumps(args)
            calls.append(
                HarnessToolCall(
                    id=str(raw.get("id") or f"call_{idx}_{len(calls)}"),
                    name=str(raw["name"]),
                    arguments=args_str,
                )
            )
        return HarnessLLMResponse(
            content=turn.content,
            tool_calls=calls,
            prompt_tokens=sum(len(str(m.get("content") or "")) for m in messages) // 4 + 1,
            completion_tokens=(len(turn.content or "") // 4) + len(calls) * 8 + 1,
        )


class CoreGatewayHarnessLLM:
    """Zero-trust LLM client proxying through Core `/internal/v1/llm/chat` (zero keys in Harness)."""

    def __init__(
        self,
        rpc: Any,
        *,
        model: str,
        fast_model: str | None = None,
        explicit_model_override: bool = False,
    ) -> None:
        self._rpc = rpc
        self.model = model
        self.fast_model = (fast_model or "").strip() or model
        self.explicit_model_override = explicit_model_override
        self.resolved_primary_model: str | None = model if explicit_model_override else None

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
        temperature: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> HarnessLLMResponse:
        from vernier_contracts.rpc import InternalLlmChatRequest
        from vernier_harness.tools import CoreRpcError

        requested_model_id: str | None = None
        if tier == "primary" and self.explicit_model_override:
            requested_model_id = self.model
        req = InternalLlmChatRequest(
            messages=messages,
            tools=tools,
            model_id=requested_model_id,
            tier=tier,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
        )
        try:
            resp = await self._rpc.llm_chat(req)
        except CoreRpcError as exc:
            raise HarnessLLMError(f"LLM gateway HTTP {exc.status_code}: {exc.detail}") from exc
        except Exception as exc:
            import httpx

            if isinstance(exc, httpx.TimeoutException):
                limit = timeout_seconds or 120.0
                raise HarnessLLMError(
                    f"LLM gateway timed out after {limit:g}s. "
                    "Increase llm_timeout_seconds or switch to a faster model."
                ) from exc
            if isinstance(exc, httpx.HTTPError):
                raise HarnessLLMError(
                    f"LLM gateway connection error ({type(exc).__name__}): {exc}"
                ) from exc
            raise
        if tier == "primary" and resp.resolved_model_id:
            self.resolved_primary_model = resp.resolved_model_id
        return HarnessLLMResponse(
            content=resp.content,
            tool_calls=[
                HarnessToolCall(id=tc.id, name=tc.name, arguments=tc.arguments)
                for tc in resp.tool_calls
            ],
            prompt_tokens=resp.prompt_tokens,
            completion_tokens=resp.completion_tokens,
            cached_tokens=resp.cached_tokens,
            estimated_cost_usd=resp.estimated_cost_usd,
            resolved_model_id=resp.resolved_model_id or self.resolved_primary_model or self.model,
        )


class GatewayPlaceholderLLM:
    """Zero-key sentinel used at Harness startup when `llm_gateway_mode == 'core'`.

    Every run builds a per-run `CoreGatewayHarnessLLM` backed by Core's
    `/internal/v1/llm/chat` RPC, so Harness never initializes `AsyncOpenAI` or holds API keys.
    """

    def __init__(self, *, model: str, fast_model: str | None = None) -> None:
        self.model = model
        self.fast_model = (fast_model or "").strip() or model

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        tier: ModelTier = "primary",
        temperature: float = 0.2,
        timeout_seconds: float | None = None,
    ) -> HarnessLLMResponse:
        del messages, tools, tier, temperature, timeout_seconds
        raise HarnessLLMError(
            "Direct LLM calls are disabled in LLM_GATEWAY_MODE=core; route via CoreGatewayHarnessLLM."
        )


def build_harness_llm(settings: HarnessSettings) -> HarnessLLMClient:
    if settings.llm_provider == "mock":
        if settings.omni_mock_script and settings.omni_mock_script.is_file():
            return MockHarnessLLM.from_file(settings.omni_mock_script)
        return MockHarnessLLM()
    if settings.llm_gateway_mode == "core":
        return GatewayPlaceholderLLM(
            model=settings.llm_model,
            fast_model=settings.llm_fast_model,
        )
    base_url = (
        "https://openrouter.ai/api/v1"
        if settings.llm_provider == "openrouter"
        else settings.llm_base_url
    )
    return OpenAIHarnessLLM(
        base_url=base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        fast_model=settings.llm_fast_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )
