"""Environment and DB-backed runtime configuration for the standalone `vernier-harness` service.

Operational limits, timeouts, and budgets come strictly from DB `runtime_settings` (Admin UI),
never from `config/agents.yaml` or `config/llm.yaml`.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from vernier_contracts.settings_v2 import RuntimeLimitsConfig


class HarnessResearchLimits(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_steps: int = Field(default=25, ge=3, le=100)
    max_tool_calls: int = Field(default=40, ge=5, le=200)
    max_tokens: int = Field(default=120_000, ge=4_000, le=2_000_000)
    default_timeout_seconds: int = Field(default=600, ge=30, le=3_600)
    llm_timeout_seconds: float = Field(default=120.0, ge=10.0, le=600.0)
    sandbox_timeout_seconds: float = Field(default=60.0, ge=5.0, le=300.0)
    require_hitl_for_actions: bool = True
    mandatory_visual_fallback: bool = True
    override_keys: frozenset[str] = Field(default_factory=frozenset)


def merge_runtime_limits(
    base: HarnessResearchLimits, db_values: dict[str, Any]
) -> HarnessResearchLimits:
    """Overlay DB `runtime_settings(global, limits)` onto `base`, tracking overridden keys."""
    if not db_values:
        return base
    defaults = RuntimeLimitsConfig().model_dump()
    candidate = {
        **defaults,
        **{k: v for k, v in db_values.items() if k in defaults and v is not None},
    }
    try:
        parsed = RuntimeLimitsConfig.model_validate(candidate)
    except ValidationError:
        return base
    overrides: set[str] = set()
    for db_key, target_key in (
        ("max_steps", "max_steps"),
        ("max_tool_calls", "max_tool_calls"),
        ("max_tokens_per_run", "max_tokens"),
        ("wall_clock_seconds", "default_timeout_seconds"),
        ("llm_timeout_seconds", "llm_timeout_seconds"),
        ("sandbox_timeout_seconds", "sandbox_timeout_seconds"),
    ):
        if db_key in db_values and db_values[db_key] is not None:
            overrides.add(target_key)
    return base.model_copy(
        update={
            "max_steps": parsed.max_steps,
            "max_tool_calls": parsed.max_tool_calls,
            "max_tokens": parsed.max_tokens_per_run,
            "default_timeout_seconds": parsed.wall_clock_seconds,
            "llm_timeout_seconds": float(parsed.llm_timeout_seconds),
            "sandbox_timeout_seconds": float(parsed.sandbox_timeout_seconds),
            "override_keys": frozenset(overrides),
        }
    )


class HarnessSettings(BaseSettings):
    """Runtime settings for `vernier-harness` (never holds `OMNI_BI_MASTER_KEY` or S3 secrets)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    omni_database_url: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OMNI_DATABASE_URL", "DATABASE_URL", "omni_database_url"),
    )
    pg_pool_min_size: int = 2
    pg_pool_max_size: int = 8

    redis_url: SecretStr | None = None
    redis_claim_idle_ms: int = 120_000
    redis_reap_interval_seconds: float = 30.0
    redis_max_deliveries: int = 5
    redis_block_ms: int = 2_000

    core_internal_url: str = "http://127.0.0.1:8000"
    internal_service_token: SecretStr | None = None
    core_rpc_timeout_seconds: float = 45.0

    sandbox_url: str = "http://vernier-sandbox:8090"
    sandbox_timeout_seconds: float = 60.0
    plugin_cache_dir: Path = Path("/tmp/vernier_plugins")
    plugin_reload_enabled: bool = True
    settings_reload_enabled: bool = True
    reflector_enabled: bool = True
    batch_enabled: bool = True

    llm_provider: Literal["openai", "openrouter", "mock"] = "openai"
    llm_gateway_mode: Literal["core", "direct"] = "core"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_fast_model: str | None = None
    llm_timeout_seconds: float = 120.0
    omni_mock_script: Path | None = None

    omni_config_dir: Path = Path("config")
    project_memory_char_limit: int = Field(default=2_500, ge=100, le=20_000)
    user_memory_char_limit: int = Field(default=1_375, ge=100, le=10_000)
    max_context_tokens: int = Field(default=12_000, ge=1_000, le=200_000)
    tier1_max_tokens: int = 700
    tier2_max_tokens: int = 500
    default_timeout_seconds: int = 600

    harness_health_host: str = "0.0.0.0"
    harness_health_port: int = 8082
    harness_concurrency: int = Field(default=4, ge=1, le=64)
    pod_name: str = Field(
        default_factory=lambda: os.environ.get("HOSTNAME") or socket.gethostname()
    )

    def load_agents_policy(self) -> HarnessResearchLimits:
        """Load non-limit policy flags from `config/agents.yaml`; limits come strictly from DB."""
        defaults = RuntimeLimitsConfig()
        base = HarnessResearchLimits(
            max_steps=defaults.max_steps,
            max_tool_calls=defaults.max_tool_calls,
            max_tokens=defaults.max_tokens_per_run,
            default_timeout_seconds=defaults.wall_clock_seconds,
            llm_timeout_seconds=float(defaults.llm_timeout_seconds),
            sandbox_timeout_seconds=float(defaults.sandbox_timeout_seconds),
        )
        path = self.omni_config_dir / "agents.yaml"
        if not path.is_file():
            return base
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return base
        raw_research = raw.get("research")
        raw_approvals = raw.get("approvals")
        research: dict[str, Any] = raw_research if isinstance(raw_research, dict) else {}
        approvals: dict[str, Any] = raw_approvals if isinstance(raw_approvals, dict) else {}
        return base.model_copy(
            update={
                "require_hitl_for_actions": bool(approvals.get("require_hitl_for_actions", True)),
                "mandatory_visual_fallback": bool(research.get("mandatory_visual_fallback", True)),
            }
        )

    def load_access_policy(self) -> dict[str, Any]:
        path = self.omni_config_dir / "access.yaml"
        if not path.is_file():
            return {}
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}

    def load_planner_prompt(self) -> str | None:
        path = self.omni_config_dir / "prompts" / "planner.yaml"
        if not path.is_file():
            return None
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("template"), str) and raw["template"].strip():
            return raw["template"].rstrip()
        return None
