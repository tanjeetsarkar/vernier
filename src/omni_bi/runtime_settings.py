"""DB-backed live runtime limits cache with zero-restart Redis Pub/Sub propagation.

Operational limits, timeouts, and default monthly quotas are managed strictly by Admins via
the Settings UI (`runtime_settings` table), never through YAML config files.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from datetime import UTC, datetime
from typing import Any, Protocol, cast

from pydantic import ValidationError

from omni_bi.store.redis_setup import CHANNEL_SETTINGS_UPDATED
from vernier_contracts.settings_v2 import (
    RuntimeLimitsConfig,
    SecuritySettingsConfig,
    SettingsUpdatedEvent,
)

log = logging.getLogger(__name__)

GLOBAL_SCOPE = "global"
LIMITS_CATEGORY = "limits"
SECURITY_CATEGORY = "security"
RELOAD_FALLBACK_SECONDS = 30.0

DEFAULT_OPENROUTER_PROVIDER_ID = "openrouter"
DEFAULT_OPENROUTER_MODEL_ID = "openrouter/free"
DEFAULT_OLLAMA_EMBED_PROVIDER_ID = "ollama-local"
DEFAULT_OLLAMA_EMBED_MODEL_ID = "nomic-embed-text"


async def ensure_default_providers(store: Any, settings: Any) -> list[str]:
    """Idempotently seed default OpenRouter chat & local Ollama embedding providers.

    Never overwrites existing rows, so user-entered API keys, models, or disabled flags persist.
    """
    list_fn = getattr(store, "list_llm_providers", None)
    get_fn = getattr(store, "get_llm_provider", None)
    upsert_fn = getattr(store, "upsert_llm_provider", None)
    if not (callable(list_fn) and callable(get_fn) and callable(upsert_fn)):
        return []
    get_provider = cast(Callable[[str], Awaitable[dict[str, Any] | None]], get_fn)
    upsert_provider = cast(Callable[[dict[str, Any]], Awaitable[dict[str, Any]]], upsert_fn)
    seeded: list[str] = []
    if await get_provider(DEFAULT_OPENROUTER_PROVIDER_ID) is None:
        await upsert_provider(
            {
                "provider_id": DEFAULT_OPENROUTER_PROVIDER_ID,
                "display_name": "OpenRouter",
                "kind": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "encrypted_api_key": None,
                "models": [
                    {
                        "model_id": DEFAULT_OPENROUTER_MODEL_ID,
                        "provider_id": DEFAULT_OPENROUTER_PROVIDER_ID,
                        "display_name": "OpenRouter Free",
                        "tier": "deep_research",
                        "context_window": 128_000,
                        "input_cost_per_1m_usd": 0.0,
                        "output_cost_per_1m_usd": 0.0,
                        "user_selectable": True,
                        "supports_vision": False,
                    }
                ],
                "enabled": True,
            }
        )
        seeded.append(DEFAULT_OPENROUTER_PROVIDER_ID)
    if await get_provider(DEFAULT_OLLAMA_EMBED_PROVIDER_ID) is None:
        embed_url = (
            str(getattr(settings, "embedding_base_url", None) or "").strip()
            or "http://localhost:11434/v1"
        )
        embed_model = (
            str(getattr(settings, "embedding_model", None) or "").strip()
            or DEFAULT_OLLAMA_EMBED_MODEL_ID
        )
        await upsert_provider(
            {
                "provider_id": DEFAULT_OLLAMA_EMBED_PROVIDER_ID,
                "display_name": "Local Ollama (Embeddings)",
                "kind": "openai_compat",
                "base_url": embed_url,
                "encrypted_api_key": None,
                "models": [
                    {
                        "model_id": embed_model,
                        "provider_id": DEFAULT_OLLAMA_EMBED_PROVIDER_ID,
                        "display_name": f"{embed_model} (Local)",
                        "tier": "embedding",
                        "context_window": 8_192,
                        "input_cost_per_1m_usd": 0.0,
                        "output_cost_per_1m_usd": 0.0,
                        "user_selectable": False,
                        "supports_vision": False,
                    }
                ],
                "enabled": True,
            }
        )
        seeded.append(DEFAULT_OLLAMA_EMBED_PROVIDER_ID)
    return seeded


async def load_security_settings(store: RuntimeSettingsStore, settings: Any) -> SecuritySettingsConfig:
    """Load DB-backed security governance policy overlaid on startup defaults."""
    raw = await store.get_runtime_settings(GLOBAL_SCOPE, SECURITY_CATEGORY)
    defaults = SecuritySettingsConfig(
        plugin_allow_auto_activate_tier_a=bool(
            getattr(settings, "plugin_allow_auto_activate_tier_a", False)
        ),
        require_hitl_for_actions=bool(
            getattr(
                getattr(getattr(settings, "modular", None), "agents", None),
                "approvals",
                None,
            )
            and settings.modular.agents.approvals.require_hitl_for_actions
        ),
    ).model_dump()
    merged = {**defaults, **{k: v for k, v in raw.items() if k in defaults and v is not None}}
    try:
        return SecuritySettingsConfig.model_validate(merged)
    except ValidationError as exc:
        log.warning("Invalid security runtime_settings ignored: %s", exc)
        return SecuritySettingsConfig()


class RuntimeSettingsStore(Protocol):
    async def get_runtime_settings(self, scope: str, category: str) -> dict[str, Any]: ...

    async def upsert_runtime_settings(
        self,
        scope: str,
        category: str,
        values: dict[str, Any],
        *,
        updated_by: str | None = None,
    ) -> None: ...


class RuntimeConfigCache:
    """In-memory snapshot of `RuntimeLimitsConfig` synced across Core replicas via Redis."""

    def __init__(self, initial: RuntimeLimitsConfig | None = None) -> None:
        self._limits = initial or RuntimeLimitsConfig()
        self._lock = asyncio.Lock()

    def effective_limits(self) -> RuntimeLimitsConfig:
        """Return the immutable current `RuntimeLimitsConfig` snapshot."""
        return self._limits

    async def load_from_store(self, store: RuntimeSettingsStore) -> RuntimeLimitsConfig:
        """Reload `runtime_settings(global, limits)` over Pydantic defaults."""
        raw = await store.get_runtime_settings(GLOBAL_SCOPE, LIMITS_CATEGORY)
        defaults = RuntimeLimitsConfig().model_dump()
        merged = {
            **defaults,
            **{k: v for k, v in raw.items() if k in defaults and v is not None},
        }
        try:
            validated = RuntimeLimitsConfig.model_validate(merged)
        except ValidationError as exc:
            log.warning("Invalid runtime_settings rows ignored; falling back to defaults: %s", exc)
            validated = RuntimeLimitsConfig()
        async with self._lock:
            self._limits = validated
        return validated

    async def apply_and_publish(
        self,
        store: RuntimeSettingsStore,
        bus: Any | None,
        limits: RuntimeLimitsConfig,
        *,
        actor_id: str | None = None,
    ) -> RuntimeLimitsConfig:
        """Persist updated limits, refresh local cache, and notify sibling replicas."""
        payload = limits.model_dump(mode="json")
        await store.upsert_runtime_settings(
            GLOBAL_SCOPE,
            LIMITS_CATEGORY,
            payload,
            updated_by=actor_id,
        )
        async with self._lock:
            self._limits = limits
        publish_control = getattr(bus, "publish_control", None)
        if callable(publish_control):
            event = SettingsUpdatedEvent(
                scope=GLOBAL_SCOPE,
                category=LIMITS_CATEGORY,
                keys=sorted(payload.keys()),
                updated_at=datetime.now(UTC).isoformat(),
                updated_by=actor_id,
            )
            await cast(Callable[..., Awaitable[int]], publish_control)(
                CHANNEL_SETTINGS_UPDATED, event
            )
        return limits

    async def listen_loop(
        self,
        bus: Any,
        store: RuntimeSettingsStore,
        stop_event: asyncio.Event,
    ) -> None:
        """Subscribe to `vernier:control:settings:updated` with reconnect backoff + safety poll."""
        subscribe_control = getattr(bus, "subscribe_control", None)
        if not callable(subscribe_control):
            return
        sub_fn = cast(
            Callable[[str], AbstractAsyncContextManager[asyncio.Queue[dict[str, Any]]]],
            subscribe_control,
        )
        backoff = 1.0
        while not stop_event.is_set():
            try:
                async with sub_fn(CHANNEL_SETTINGS_UPDATED) as queue:
                    backoff = 1.0
                    # Refresh on (re)subscribe so missed events during disconnect self-heal.
                    with suppress(Exception):
                        await self.load_from_store(store)
                    while not stop_event.is_set():
                        try:
                            msg = await asyncio.wait_for(
                                queue.get(), timeout=RELOAD_FALLBACK_SECONDS
                            )
                        except TimeoutError:
                            with suppress(Exception):
                                await self.load_from_store(store)
                            continue
                        if not isinstance(msg, dict):
                            continue
                        if msg.get("category") in (None, LIMITS_CATEGORY):
                            await self.load_from_store(store)
                            log.info("settings.reloaded scope=%s category=%s", msg.get("scope"), msg.get("category"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if stop_event.is_set():
                    return
                log.warning("Settings Pub/Sub listener reconnecting after error: %s", exc)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                    return
                except TimeoutError:
                    backoff = min(backoff * 2.0, 15.0)
