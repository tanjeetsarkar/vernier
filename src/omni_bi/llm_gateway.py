"""Zero-trust multi-provider LLM gateway executing strictly inside `vernier-core`.

Decrypted provider API keys from `llm_providers.encrypted_api_key` never leave Core.
`vernier-harness` sends completion requests to `POST /internal/v1/llm/chat` and receives
normalized content, tool calls, token/cache counts, and server-computed USD pricing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

import httpx

from omni_bi.config import Settings
from omni_bi.provider_probe import _DEFAULT_BASE_URLS, validate_provider_url
from omni_bi.redact import redact_text
from omni_bi.security.secrets import SecretsCipher, SecretsError
from omni_bi.telemetry_usage import DEFAULT_MODEL_PRICING_PER_1M, estimate_cost_usd
from vernier_contracts.rpc import InternalLlmChatResponse, InternalLlmToolCall
from vernier_contracts.settings_v2 import ModelCatalogItem, ProviderKind, RuntimeLimitsConfig

log = logging.getLogger(__name__)

_PLACEHOLDER_KEYS = frozenset({"", "ollama"})
_CLOUD_KINDS = frozenset({"openrouter", "openai", "anthropic", "gemini", "azure"})


class ModelNotAllowedError(PermissionError):
    """Raised when a requested model is disabled, non-selectable, or user override is off."""


class ProviderNotConfiguredError(RuntimeError):
    """Raised when a selected provider lacks a required API key or base URL."""


class LlmGatewayError(RuntimeError):
    """Raised when the upstream provider fails or returns an invalid completion payload."""


class LlmGatewayTimeoutError(LlmGatewayError):
    """Raised when the upstream provider exceeds `timeout_seconds`."""


@dataclass(frozen=True)
class ResolvedModelTarget:
    provider_id: str
    display_name: str
    kind: ProviderKind
    base_url: str
    api_key: str | None
    model: ModelCatalogItem


def compute_model_cost_usd(
    model: ModelCatalogItem,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    """Compute USD spend from catalog rates, falling back to built-in pricing table."""
    if prompt_tokens <= 0 and completion_tokens <= 0:
        return 0.0
    in_rate = float(model.input_cost_per_1m_usd or 0.0)
    out_rate = float(model.output_cost_per_1m_usd or 0.0)
    if in_rate > 0.0 or out_rate > 0.0:
        cost = (max(0, prompt_tokens) * in_rate + max(0, completion_tokens) * out_rate) / 1_000_000.0
        return round(cost, 8)
    lowered = model.model_id.lower()
    if lowered.endswith(":free") or lowered == "openrouter/free":
        return 0.0
    return estimate_cost_usd(model.model_id, prompt_tokens, completion_tokens, pricing=DEFAULT_MODEL_PRICING_PER_1M)


def _strip_internal_markers(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        cleaned.append({k: v for k, v in msg.items() if not k.startswith("_")})
    return cleaned


def _to_anthropic_payload(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    model_id: str,
    temperature: float,
) -> dict[str, Any]:
    """Translate OpenAI-style messages (preserving `_cache_breakpoint`) to Anthropic Messages API."""
    system_blocks: list[dict[str, Any]] = []
    conv: list[dict[str, Any]] = []

    for msg in messages:
        role = str(msg.get("role") or "")
        content = msg.get("content")
        has_bp = bool(msg.get("_cache_breakpoint"))
        if role == "system":
            if isinstance(content, str) and content:
                block: dict[str, Any] = {"type": "text", "text": content}
                if has_bp:
                    block["cache_control"] = {"type": "ephemeral"}
                system_blocks.append(block)
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if isinstance(content, str) and content:
                blocks.append({"type": "text", "text": content})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    parsed_args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                        "name": str(fn.get("name") or ""),
                        "input": parsed_args if isinstance(parsed_args, dict) else {},
                    }
                )
            if blocks:
                conv.append({"role": "assistant", "content": blocks})
            continue
        if role == "tool":
            conv.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": str(msg.get("tool_call_id") or ""),
                            "content": str(content or ""),
                        }
                    ],
                }
            )
            continue
        conv.append({"role": "user", "content": str(content or "")})

    payload: dict[str, Any] = {
        "model": model_id,
        "max_tokens": 4096,
        "messages": conv,
        "temperature": temperature,
    }
    if system_blocks:
        payload["system"] = system_blocks
    if tools:
        ant_tools: list[dict[str, Any]] = []
        for t in tools:
            fn = t.get("function") or t
            ant_tools.append(
                {
                    "name": str(fn.get("name") or ""),
                    "description": str(fn.get("description") or ""),
                    "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
                }
            )
        payload["tools"] = ant_tools
    return payload


def _to_gemini_payload(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    temperature: float,
) -> dict[str, Any]:
    """Translate OpenAI-style messages into Gemini `generateContent` JSON."""
    sys_parts: list[dict[str, Any]] = []
    contents: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "")
        text = str(msg.get("content") or "")
        if role == "system":
            if text:
                sys_parts.append({"text": text})
        elif role == "assistant":
            parts: list[dict[str, Any]] = []
            if text:
                parts.append({"text": text})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                try:
                    parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    parsed = {}
                parts.append(
                    {"functionCall": {"name": str(fn.get("name") or ""), "args": parsed if isinstance(parsed, dict) else {}}}
                )
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": str(msg.get("tool_call_id") or "tool"),
                                "response": {"output": text},
                            }
                        }
                    ],
                }
            )
        else:
            contents.append({"role": "user", "parts": [{"text": text}]})

    payload: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {"temperature": temperature},
    }
    if sys_parts:
        payload["systemInstruction"] = {"parts": sys_parts}
    if tools:
        payload["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": str((t.get("function") or t).get("name") or ""),
                        "description": str((t.get("function") or t).get("description") or ""),
                        "parameters": (t.get("function") or t).get("parameters")
                        or {"type": "object", "properties": {}},
                    }
                    for t in tools
                ]
            }
        ]
    return payload


def _decrypt_key(
    row: dict[str, Any],
    settings: Settings,
    cipher: SecretsCipher,
) -> str | None:
    enc = row.get("encrypted_api_key")
    if enc:
        try:
            return cipher.decrypt_text(str(enc))
        except SecretsError as exc:
            raise ProviderNotConfiguredError(f"Could not decrypt API key for {row['provider_id']}: {exc}") from exc
    env_key = (settings.llm_api_key or "").strip()
    kind = str(row.get("kind") or "")
    provider_id = str(row.get("provider_id") or "")
    if env_key and env_key not in _PLACEHOLDER_KEYS and (
        kind == settings.llm_provider or provider_id == settings.llm_provider
    ):
        return env_key
    if kind in _CLOUD_KINDS:
        return None
    return env_key or "ollama"


async def resolve_model_target(
    store: Any,
    settings: Settings,
    *,
    requested_model_id: str | None,
    user_id: str,
    user_role: str,
    limits: RuntimeLimitsConfig,
    tier: Literal["primary", "fast"] = "primary",
) -> ResolvedModelTarget:
    """Validate and resolve the target provider + model while keeping keys strictly in Core."""
    explicit = (requested_model_id or "").strip() or None
    if explicit and not limits.allow_user_model_override and user_role != "admin":
        raise ModelNotAllowedError("user model overrides are disabled by your administrator")

    user_default: str | None = None
    get_user = getattr(store, "get_local_user_by_id", None)
    if callable(get_user) and user_id:
        get_user_fn = cast(Callable[[str], Awaitable[dict[str, Any] | None]], get_user)
        user_row = await get_user_fn(user_id)
        if user_row and user_row.get("default_model_id"):
            user_default = str(user_row["default_model_id"]).strip() or None

    env_default = (
        (settings.modular.llm.models.fast.strip() or settings.llm_model)
        if tier == "fast"
        else settings.llm_model
    )
    target_id = explicit or user_default or env_default

    providers = await store.list_llm_providers()
    catalog: list[tuple[dict[str, Any], ModelCatalogItem]] = []
    for prov in providers:
        if not prov.get("enabled", True):
            continue
        for raw_m in prov.get("models") or []:
            item = ModelCatalogItem.model_validate({**raw_m, "provider_id": prov["provider_id"]})
            if item.tier != "embedding":
                catalog.append((prov, item))

    match: tuple[dict[str, Any], ModelCatalogItem] | None = None
    for prov, item in catalog:
        if item.model_id == target_id and item.user_selectable:
            match = (prov, item)
            break

    if match is None:
        if explicit is not None:
            raise ModelNotAllowedError(f"model '{explicit}' is not in the admin allowlist")
        if catalog:
            selectable = [(p, m) for p, m in catalog if m.user_selectable]
            if selectable:
                match = selectable[0]

    cipher = SecretsCipher(settings.omni_bi_master_key)
    if match is not None:
        prov_row, model_item = match
        kind: ProviderKind = prov_row["kind"]
        base_url = (str(prov_row.get("base_url") or "") or _DEFAULT_BASE_URLS.get(kind, "")).strip().rstrip("/")
        if not base_url:
            raise ProviderNotConfiguredError(f"base_url is required for provider '{prov_row['provider_id']}'")
        api_key = _decrypt_key(prov_row, settings, cipher)
        if kind in _CLOUD_KINDS and not api_key:
            raise ProviderNotConfiguredError(
                f"{prov_row['display_name']} API key is not configured yet. "
                "Add it in Settings -> Models & Providers."
            )
        return ResolvedModelTarget(
            provider_id=str(prov_row["provider_id"]),
            display_name=str(prov_row["display_name"]),
            kind=kind,
            base_url=base_url,
            api_key=api_key,
            model=model_item,
        )

    # Env fallback when no selectable DB models exist at all.
    fallback_kind: ProviderKind = (
        "openrouter" if settings.llm_provider == "openrouter" else "openai_compat"
    )
    fallback_base = (
        "https://openrouter.ai/api/v1"
        if fallback_kind == "openrouter"
        else settings.llm_base_url.rstrip("/")
    )
    fallback_key = (settings.llm_api_key or "").strip()
    if fallback_kind == "openrouter" and fallback_key in _PLACEHOLDER_KEYS:
        raise ProviderNotConfiguredError(
            "OpenRouter API key is not configured yet. Add it in Settings -> Models & Providers."
        )
    return ResolvedModelTarget(
        provider_id=settings.llm_provider,
        display_name=settings.llm_provider,
        kind=fallback_kind,
        base_url=fallback_base,
        api_key=fallback_key or "ollama",
        model=ModelCatalogItem(
            model_id=env_default,
            provider_id=settings.llm_provider,
            display_name=env_default,
            tier="fast" if tier == "fast" else "deep_research",
            context_window=128_000,
        ),
    )


async def execute_gateway_chat(
    target: ResolvedModelTarget,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float = 0.2,
    timeout_seconds: float = 120.0,
    allow_private_hosts: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Any = None,
) -> InternalLlmChatResponse:
    """Invoke the resolved upstream provider strictly from Core with SSRF protection."""
    validate_kwargs: dict[str, Any] = {"allow_private_hosts": allow_private_hosts}
    if resolver is not None:
        validate_kwargs["resolver"] = resolver
    await asyncio.to_thread(validate_provider_url, target.base_url, **validate_kwargs)

    try:
        async with asyncio.timeout(timeout_seconds):
            return await _execute_gateway_chat_inner(
                target,
                messages=messages,
                tools=tools,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
                transport=transport,
            )
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise LlmGatewayTimeoutError(
            f"LLM provider '{target.provider_id}' ({target.model.model_id}) timed out after {timeout_seconds:g}s"
        ) from exc


async def _execute_gateway_chat_inner(
    target: ResolvedModelTarget,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float = 0.2,
    timeout_seconds: float = 120.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> InternalLlmChatResponse:
    if target.kind == "anthropic":
        url = f"{target.base_url}/v1/messages" if not target.base_url.endswith("/v1") else f"{target.base_url}/messages"
        headers = {
            "anthropic-version": "2023-06-01",
            "x-api-key": target.api_key or "",
            "content-type": "application/json",
        }
        payload = _to_anthropic_payload(messages, tools, model_id=target.model.model_id, temperature=temperature)
        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False, transport=transport) as client:
            resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise LlmGatewayError(redact_text(f"Anthropic HTTP {resp.status_code}: {resp.text[:300]}", 400))
        data = resp.json()
        text_parts: list[str] = []
        calls: list[InternalLlmToolCall] = []
        for blk in data.get("content") or []:
            if not isinstance(blk, dict):
                continue
            if blk.get("type") == "text":
                text_parts.append(str(blk.get("text") or ""))
            elif blk.get("type") == "tool_use":
                calls.append(
                    InternalLlmToolCall(
                        id=str(blk.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                        name=str(blk.get("name") or ""),
                        arguments=json.dumps(blk.get("input") or {}),
                    )
                )
        usage = data.get("usage") or {}
        p_tok = int(usage.get("input_tokens") or 0)
        c_tok = int(usage.get("output_tokens") or 0)
        cached = int(usage.get("cache_read_input_tokens") or 0)
        return InternalLlmChatResponse(
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=calls,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            cached_tokens=cached,
            estimated_cost_usd=compute_model_cost_usd(target.model, p_tok, c_tok),
            resolved_model_id=target.model.model_id,
            provider_id=target.provider_id,
        )

    if target.kind == "gemini":
        url = f"{target.base_url}/models/{target.model.model_id}:generateContent"
        headers = {
            "x-goog-api-key": target.api_key or "",
            "content-type": "application/json",
        }
        payload = _to_gemini_payload(messages, tools, temperature=temperature)
        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False, transport=transport) as client:
            resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise LlmGatewayError(redact_text(f"Gemini HTTP {resp.status_code}: {resp.text[:300]}", 400))
        data = resp.json()
        candidates = data.get("candidates") or []
        parts = (((candidates[0] or {}).get("content") or {}).get("parts") or []) if candidates else []
        text_parts = []
        calls = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if "text" in part:
                text_parts.append(str(part["text"]))
            elif "functionCall" in part:
                fc = part["functionCall"] or {}
                calls.append(
                    InternalLlmToolCall(
                        id=f"call_{uuid.uuid4().hex[:12]}",
                        name=str(fc.get("name") or ""),
                        arguments=json.dumps(fc.get("args") or {}),
                    )
                )
        um = data.get("usageMetadata") or {}
        p_tok = int(um.get("promptTokenCount") or 0)
        c_tok = int(um.get("candidatesTokenCount") or 0)
        cached = int(um.get("cachedContentTokenCount") or 0)
        return InternalLlmChatResponse(
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=calls,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            cached_tokens=cached,
            estimated_cost_usd=compute_model_cost_usd(target.model, p_tok, c_tok),
            resolved_model_id=target.model.model_id,
            provider_id=target.provider_id,
        )

    # OpenAI / OpenRouter / Azure / OpenAI-compatible wire path
    clean_msgs = _strip_internal_markers(messages)
    url = f"{target.base_url}/chat/completions"
    headers = {"content-type": "application/json"}
    if target.kind == "azure":
        if target.api_key:
            headers["api-key"] = target.api_key
    elif target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    payload = {
        "model": target.model.model_id,
        "messages": clean_msgs,
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False, transport=transport) as client:
        resp = await client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400 and "temperature" in payload and "temperature" in resp.text.lower():
            payload.pop("temperature", None)
            resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise LlmGatewayError(redact_text(f"HTTP {resp.status_code}: {resp.text[:300]}", 400))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise LlmGatewayError("LLM returned zero choices")
    msg = (choices[0] or {}).get("message") or {}
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        if not fn.get("name"):
            continue
        calls.append(
            InternalLlmToolCall(
                id=str(tc.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                name=str(fn["name"]),
                arguments=str(fn.get("arguments") or "{}"),
            )
        )
    usage = data.get("usage") or {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    return InternalLlmChatResponse(
        content=msg.get("content"),
        tool_calls=calls,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        cached_tokens=cached,
        estimated_cost_usd=compute_model_cost_usd(target.model, p_tok, c_tok),
        resolved_model_id=target.model.model_id,
        provider_id=target.provider_id,
    )
