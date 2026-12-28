"""Environment and YAML configuration for the standalone `vernier-harness` service."""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class HarnessResearchLimits(BaseModel):
    model_config = ConfigDict(extra="ignore")

    max_steps: int = Field(default=12, ge=1, le=100)
    max_tool_calls: int = Field(default=24, ge=1, le=1000)
    max_tokens: int = Field(default=500_000, ge=100)
    default_timeout_seconds: int = Field(default=180, ge=5, le=3600)
    require_hitl_for_actions: bool = True
    mandatory_visual_fallback: bool = True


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
    sandbox_timeout_seconds: float = 35.0
    plugin_cache_dir: Path = Path("/tmp/vernier_plugins")
    plugin_reload_enabled: bool = True
    reflector_enabled: bool = True
    batch_enabled: bool = True

    llm_provider: Literal["openai", "openrouter", "mock"] = "openai"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_fast_model: str | None = None
    llm_timeout_seconds: float = 120.0
    omni_mock_script: Path | None = None

    omni_config_dir: Path = Path("config")
    project_memory_char_limit: int = Field(default=2_500, ge=100, le=20_000)
    user_memory_char_limit: int = Field(default=1_500, ge=100, le=10_000)
    max_context_tokens: int = Field(default=12_000, ge=1_000, le=200_000)
    tier1_max_tokens: int = 700
    tier2_max_tokens: int = 500
    default_timeout_seconds: int = 180

    harness_health_host: str = "0.0.0.0"
    harness_health_port: int = 8082
    harness_concurrency: int = Field(default=4, ge=1, le=64)
    pod_name: str = Field(
        default_factory=lambda: os.environ.get("HOSTNAME") or socket.gethostname()
    )

    def load_agents_yaml(self) -> HarnessResearchLimits:
        """Load live limits from `config/agents.yaml` when mounted; fall back to defaults."""
        path = self.omni_config_dir / "agents.yaml"
        if not path.is_file():
            return HarnessResearchLimits(default_timeout_seconds=self.default_timeout_seconds)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return HarnessResearchLimits(default_timeout_seconds=self.default_timeout_seconds)
        raw_research = raw.get("research")
        raw_approvals = raw.get("approvals")
        research: dict[str, Any] = raw_research if isinstance(raw_research, dict) else {}
        approvals: dict[str, Any] = raw_approvals if isinstance(raw_approvals, dict) else {}
        return HarnessResearchLimits(
            max_steps=int(research.get("max_steps", 12)),
            max_tool_calls=int(research.get("max_tool_calls", 24)),
            max_tokens=int(research.get("max_tokens", 500_000)),
            default_timeout_seconds=int(
                research.get("default_timeout_seconds", self.default_timeout_seconds)
            ),
            require_hitl_for_actions=bool(approvals.get("require_hitl_for_actions", True)),
            mandatory_visual_fallback=bool(research.get("mandatory_visual_fallback", True)),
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
