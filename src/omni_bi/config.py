"""Environment-driven settings (`.env` supported). See `.env.example` for every option."""

from __future__ import annotations

import json
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from omni_bi.config_loader import (
    ModularConfig,
    YamlConfigSettingsSource,
    load_modular_config,
)


class McpServerConfig(BaseModel):
    """One explicitly trusted MCP endpoint and the read-only tools allowed from it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    url: str
    allowed_tools: list[str]
    timeout_seconds: float = 20.0
    max_output_chars: int = 8_000
    headers: dict[str, str] = Field(default_factory=dict)


class Settings(BaseSettings):
    """All runtime configuration. Field names map to upper-case environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    omni_data_dir: Path = Path("data")
    deployment_mode: Literal["hosted", "self_hosted"] = "self_hosted"
    omni_api_key: str | None = None
    omni_host: str = "127.0.0.1"
    omni_port: int = 8000

    llm_provider: Literal["openai", "openrouter", "mock"] = "openai"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "qwen2.5:3b"
    llm_timeout_seconds: float = 120.0
    allow_private_llm_hosts: bool = False
    embedding_model: str = "nomic-embed-text"
    embedding_dim: int = 768
    embedding_base_url: str | None = None
    embedding_api_key: SecretStr | None = None
    omni_mock_script: Path | None = None
    omni_mock_delay_ms: int = 0

    default_timeout_seconds: int = 180
    tool_timeout_seconds: float = 30.0
    route_semantic_max_distance: float = 0.55
    sql_row_limit: int = 500
    sql_timeout_seconds: float = 10.0
    omni_auto_digest_llm: bool = False

    web_search_provider: Literal["none", "searxng", "tavily", "exa"] = "none"
    web_search_url: str | None = None
    web_search_allow_private_hosts: bool = False
    web_search_max_results: int = 5
    fetch_max_bytes: int = 2_000_000
    upload_max_bytes: int = 200_000_000
    fetch_timeout_seconds: float = 15.0
    omni_contact_user_agent: str = "omni-bi/0.3 (+https://github.com/tanjeetsarkar/vernier)"
    omni_playwright_fallback: bool = False
    jina_api_key: SecretStr | None = None
    firecrawl_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    exa_api_key: SecretStr | None = None
    openalex_api_key: SecretStr | None = None
    ncbi_api_key: SecretStr | None = None
    webhook_url: str | None = None
    workflow_webhook_url: str | None = None
    workflow_webhook_secret: SecretStr | None = None
    workflow_allow_private_hosts: bool = False
    apprise_urls: SecretStr | None = None

    docling_url: str | None = None
    docling_timeout_seconds: float = 60.0

    # --- v2.1 Phase 4: Fact-Check Report Exports (WeasyPrint / CairoSVG / DOCX) ---
    export_timeout_seconds: float = Field(default=45.0, ge=5.0, le=300.0)
    export_max_concurrency: int = Field(default=2, ge=1, le=8)
    export_max_chart_rows: int = Field(default=100, ge=10, le=500)

    omni_bi_auth_mode: Literal["local", "forward_auth", "oidc"] = Field(
        default="local",
        validation_alias=AliasChoices("OMNI_BI_AUTH_MODE", "OMNI_AUTH_MODE", "omni_bi_auth_mode"),
    )
    omni_bi_master_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OMNI_BI_MASTER_KEY", "omni_bi_master_key"),
    )
    omni_session_secret: SecretStr | None = None
    omni_admin_username: str = "admin"
    omni_admin_password_hash: SecretStr | None = None
    omni_auth_required: bool = False
    omni_trusted_proxy_ips: str = ""
    omni_oidc_issuer: str | None = None
    omni_oidc_client_id: str | None = None
    omni_oidc_client_secret: SecretStr | None = None
    omni_oidc_redirect_uri: str | None = None
    omni_oidc_admin_groups: str = ""
    omni_oidc_approver_groups: str = ""
    omni_oidc_analyst_groups: str = ""

    omni_plugin_dirs: str = ""

    # --- v2.0 Dual-Backend Storage & Event Bus (Docker/K8s defaults) -----------
    store_backend: Literal["sqlite", "postgres"] = "postgres"
    blob_backend: Literal["local", "s3"] = "s3"
    bus_backend: Literal["memory", "redis"] = "redis"

    omni_database_url: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OMNI_DATABASE_URL", "DATABASE_URL", "omni_database_url"),
    )
    pg_pool_min_size: int = 2
    pg_pool_max_size: int = 10

    redis_url: SecretStr | None = None
    redis_stream_maxlen: int = 50_000
    redis_claim_idle_ms: int = 120_000

    s3_endpoint_url: str | None = None
    s3_bucket: str = "vernier"
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    s3_region: str = "us-east-1"
    s3_use_path_style: bool = True
    s3_auto_create_bucket: bool = True

    # --- v2.0 Internal Service RPC & Principal JWT -----------------------------
    internal_jwt_secret: SecretStr | None = None
    internal_jwt_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    internal_service_token: SecretStr | None = None
    internal_rpc_enabled: bool = True

    # --- v2.0 Harness Service Cutover ------------------------------------------
    harness_mode: Literal["inprocess", "remote"] = "inprocess"

    # --- v2.0 Universal Plugins, Skills & Warm Sandbox Pool --------------------
    plugin_max_bundle_bytes: int = Field(default=50_000_000, ge=10_000, le=200_000_000)
    plugin_max_extracted_bytes: int = Field(default=150_000_000, ge=10_000, le=500_000_000)
    plugin_allow_auto_activate_tier_a: bool = False
    plugin_github_allowlist: str = "github.com"
    sandbox_url: str | None = None

    omni_readyz_require_worker: bool = False
    omni_readyz_check_llm: bool = False
    worker_poll_interval_seconds: float = 1.0
    worker_heartbeat_interval_seconds: float = 15.0
    worker_heartbeat_ttl_seconds: float = 60.0
    worker_drain_timeout_seconds: float = 25.0

    mcp_enabled: bool = False
    mcp_servers_json: str = "[]"

    @field_validator("omni_contact_user_agent")
    @classmethod
    def valid_user_agent(cls, value: str) -> str:
        if not value.strip() or not value.isascii() or not value.isprintable():
            raise ValueError("OMNI_CONTACT_USER_AGENT must be printable ASCII")
        return value

    @property
    def data_dir(self) -> Path:
        return self.omni_data_dir

    @property
    def sqlite_path(self) -> Path:
        return self.omni_data_dir / "omni.db"

    @property
    def duckdb_path(self) -> Path:
        return self.omni_data_dir / "analytics.duckdb"

    @property
    def blob_dir(self) -> Path:
        return self.omni_data_dir / "blobs"

    @property
    def silver_dir(self) -> Path:
        return self.omni_data_dir / "silver"

    @property
    def silver_cache_dir(self) -> Path:
        return self.omni_data_dir / "silver_cache"

    @property
    def export_dir(self) -> Path:
        return self.omni_data_dir / "exports"

    @property
    def upload_dir(self) -> Path:
        return self.omni_data_dir / "uploads"

    @property
    def web_search_configured(self) -> bool:
        match self.web_search_provider:
            case "searxng":
                return bool(self.web_search_url)
            case "tavily":
                return bool(self.tavily_api_key)
            case "exa":
                return bool(self.exa_api_key)
            case _:
                return False

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Precedence: init kwargs > process env > .env > config/*.yaml > defaults."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )

    @cached_property
    def modular(self) -> ModularConfig:
        """Validated `config/*.yaml` sections (runtime, llm, agents, access, prompts)."""
        return load_modular_config()

    @cached_property
    def mcp_servers(self) -> list[McpServerConfig]:
        raw = json.loads(self.mcp_servers_json or "[]")
        return [McpServerConfig.model_validate(item) for item in raw]

    def ensure_dirs(self) -> None:
        for path in (
            self.omni_data_dir,
            self.blob_dir,
            self.silver_dir,
            self.silver_cache_dir,
            self.export_dir,
            self.upload_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    return Settings()
