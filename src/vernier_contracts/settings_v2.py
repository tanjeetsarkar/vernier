"""Shared v2.1 runtime settings, LLM provider catalog, and user preference contracts.

Pure Pydantic v2 models with zero imports from `omni_bi`, `duckdb`, `pandera`, or `pyarrow`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

USER_MEMORY_CHAR_LIMIT = 1_375
WORKSPACE_MEMORY_CHAR_LIMIT = 2_200

ProviderKind = Literal[
    "openai",
    "anthropic",
    "gemini",
    "openrouter",
    "azure",
    "openai_compat",
]
ModelCatalogTier = Literal["fast", "deep_research", "reasoning", "embedding"]
ExportFormat = Literal["pdf", "docx", "markdown", "html"]
ThemePreference = Literal["light", "dark", "system"]


class RuntimeLimitsConfig(BaseModel):
    """DB-backed operational limits, timeouts, and default monthly quotas (Admin UI only)."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=25, ge=3, le=100)
    max_tool_calls: int = Field(default=40, ge=5, le=200)
    max_tokens_per_run: int = Field(default=120_000, ge=4_000, le=2_000_000)
    wall_clock_seconds: int = Field(default=600, ge=30, le=3_600)
    llm_timeout_seconds: int = Field(default=120, ge=10, le=600)
    sandbox_timeout_seconds: int = Field(default=60, ge=5, le=300)
    max_report_slots: int = Field(default=10, ge=4, le=20)
    default_org_monthly_tokens: int = Field(default=10_000_000, ge=0)
    default_user_monthly_tokens: int = Field(default=1_000_000, ge=0)
    default_user_monthly_usd: float = Field(default=25.0, ge=0.0)
    warn_at_percent: int = Field(default=80, ge=50, le=99)
    allow_user_model_override: bool = True


class SecuritySettingsConfig(BaseModel):
    """DB-backed Admin governance policy for plugins, HITL, reflector, and egress."""

    model_config = ConfigDict(extra="forbid")

    plugin_allow_auto_activate_tier_a: bool = False
    require_hitl_for_actions: bool = True
    reflector_enabled: bool = True
    mcp_egress_allowlist: list[str] = Field(default_factory=list)
    ssrf_custom_allowlist: list[str] = Field(default_factory=list)
    ssrf_custom_denylist: list[str] = Field(default_factory=list)


class ModelCatalogItem(BaseModel):
    """One selectable or routing model offered by an admin-configured provider."""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1, max_length=200)
    provider_id: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    tier: ModelCatalogTier = "deep_research"
    context_window: int = Field(default=128_000, ge=1_024, le=10_000_000)
    input_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    output_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    user_selectable: bool = True
    supports_vision: bool = False


class LlmProviderPublic(BaseModel):
    """Safe provider projection returned to Admin UI (never includes secret keys)."""

    model_config = ConfigDict(extra="forbid")

    provider_id: str
    display_name: str
    kind: ProviderKind
    base_url: str | None = None
    has_api_key: bool = False
    api_key_hint: str | None = None
    models: list[ModelCatalogItem] = Field(default_factory=list)
    enabled: bool = True
    updated_at: datetime


class UserPreferences(BaseModel):
    """Per-user UI and workflow preferences persisted in `local_users` or `runtime_settings`."""

    model_config = ConfigDict(extra="forbid")

    theme: ThemePreference = "system"
    default_model_id: str | None = None
    default_export_format: ExportFormat = "pdf"
    include_fact_check_appendix: bool = True
    notifications_enabled: bool = True


class SettingsUpdatedEvent(BaseModel):
    """Redis Pub/Sub notification on `vernier:control:settings:updated`."""

    model_config = ConfigDict(extra="forbid")

    scope: str = "global"
    category: str = "limits"
    keys: list[str] = Field(default_factory=list)
    updated_at: str
    updated_by: str | None = None
