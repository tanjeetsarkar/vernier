"""Modular YAML configuration (`config/*.yaml`) and prompt template loader with Pydantic validation.

Layering precedence (highest to lowest):
1. Explicit `Settings(...)` keyword arguments
2. Process environment variables
3. `.env` file (5 bootstrap vars or legacy v1.0 overrides)
4. Optional `config/*.yaml` files (`runtime.yaml`, `llm.yaml`, `agents.yaml`, `access.yaml`)
5. Built-in defaults
"""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

_DEFER_YAML_ERRORS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "omni_defer_yaml_errors", default=False
)


@contextlib.contextmanager
def defer_yaml_errors() -> Iterator[None]:
    """Allow `Settings()` to load without YAML overrides so `omni-bi doctor` can run all checks."""
    token = _DEFER_YAML_ERRORS.set(True)
    try:
        yield
    finally:
        _DEFER_YAML_ERRORS.reset(token)

BOOTSTRAP_ENV_VARS: frozenset[str] = frozenset(
    {
        "OMNI_AUTH_MODE",
        "OMNI_BI_MASTER_KEY",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
    }
)
ACCEPTED_BOOTSTRAP_ALIASES: frozenset[str] = BOOTSTRAP_ENV_VARS | frozenset({"OMNI_BI_AUTH_MODE"})


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auth_required: bool = False
    upload_max_mb: int = Field(default=200, ge=1, le=2048)


class SqlConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_limit: int = Field(default=500, ge=1, le=50_000)
    timeout_seconds: float = Field(default=10.0, gt=0)
    memory_limit: str = "1GB"


class WorkerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    concurrency: int = Field(default=3, ge=1, le=64)
    heartbeat_ttl_seconds: float = Field(default=60.0, gt=0)


class EgressConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_private_hosts: bool = False
    fetch_timeout_seconds: float = Field(default=15.0, gt=0)


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    sql: SqlConfig = Field(default_factory=SqlConfig)
    worker: WorkerConfig = Field(default_factory=WorkerConfig)
    egress: EgressConfig = Field(default_factory=EgressConfig)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary: str = "qwen2.5:3b"
    fast: str = "qwen2.5:3b"
    embedding: str = "nomic-embed-text"


class BudgetsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_project_monthly_tokens: int = Field(default=2_000_000, ge=0)
    warn_at_percent: int = Field(default=80, ge=1, le=100)


class TimeoutsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    llm_seconds: float = Field(default=120.0, gt=0)


class LlmConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: ModelsConfig = Field(default_factory=ModelsConfig)
    budgets: BudgetsConfig = Field(default_factory=BudgetsConfig)
    timeouts: TimeoutsConfig = Field(default_factory=TimeoutsConfig)


class ResearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=12, ge=1, le=100)
    max_tool_calls: int = Field(default=24, ge=1, le=1000)
    max_tokens: int = Field(default=500_000, ge=100)
    max_facets: int = Field(default=5, ge=1, le=25)
    urls_per_facet: int = Field(default=3, ge=1, le=10)
    web_search_policy: Literal["always", "when_missing", "disabled"] = "when_missing"
    mandatory_visual_fallback: bool = True


class OntologyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_triples_per_batch: int = Field(default=8, ge=1, le=50)
    default_visible_nodes: int = Field(default=25, ge=5, le=200)


class ApprovalsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    require_hitl_for_actions: bool = True


class AgentsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    research: ResearchConfig = Field(default_factory=ResearchConfig)
    ontology: OntologyConfig = Field(default_factory=OntologyConfig)
    approvals: ApprovalsConfig = Field(default_factory=ApprovalsConfig)


class RolesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_new_user: Literal["viewer", "analyst"] = "analyst"
    oidc_group_map: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "admin": ["vernier-admins"],
            "approver": ["vernier-approvers"],
            "analyst": ["vernier-analysts"],
        }
    )


class ExtensionsPolicyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_analyst_custom_packs: bool = True
    allow_analyst_mcp_servers: bool = False


class AccessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roles: RolesConfig = Field(default_factory=RolesConfig)
    extensions: ExtensionsPolicyConfig = Field(default_factory=ExtensionsPolicyConfig)


class PromptTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1.0"
    description: str = ""
    template: str


class ModularConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    access: AccessConfig = Field(default_factory=AccessConfig)
    prompts: dict[str, PromptTemplate] = Field(default_factory=dict)
    loaded_files: list[str] = Field(default_factory=list)


def resolve_config_dir(config_dir: Path | None = None) -> Path:
    if config_dir is not None:
        return config_dir
    return Path(os.environ.get("OMNI_CONFIG_DIR", "config"))


def _read_yaml_dict(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {path}: {exc}") from exc
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"expected a YAML mapping at top level in {path}")
    return raw


def _validate_section[M: BaseModel](path: Path, model_cls: type[M], data: dict[str, Any]) -> M:
    try:
        return model_cls.model_validate(data)
    except Exception as exc:
        raise ValueError(f"invalid config in {path}: {exc}") from exc


def load_prompt(name: str, config_dir: Path | None = None) -> PromptTemplate | None:
    """Load `config/prompts/<name>.yaml` if it exists; return `None` otherwise."""
    path = resolve_config_dir(config_dir) / "prompts" / f"{name}.yaml"
    if not path.is_file():
        return None
    data = _read_yaml_dict(path)
    return _validate_section(path, PromptTemplate, data)


def load_modular_config(config_dir: Path | None = None) -> ModularConfig:
    """Load and validate all optional `config/*.yaml` and `config/prompts/*.yaml` files."""
    base = resolve_config_dir(config_dir)
    loaded: list[str] = []

    def load_file[M: BaseModel](filename: str, model_cls: type[M]) -> M:
        path = base / filename
        if not path.is_file():
            return model_cls()
        data = _read_yaml_dict(path)
        loaded.append(str(path))
        return _validate_section(path, model_cls, data)

    runtime = load_file("runtime.yaml", RuntimeConfig)
    llm = load_file("llm.yaml", LlmConfig)
    agents = load_file("agents.yaml", AgentsConfig)
    access = load_file("access.yaml", AccessConfig)

    prompts: dict[str, PromptTemplate] = {}
    prompts_dir = base / "prompts"
    if prompts_dir.is_dir():
        for prompt_file in sorted(prompts_dir.glob("*.yaml")):
            data = _read_yaml_dict(prompt_file)
            prompts[prompt_file.stem] = _validate_section(prompt_file, PromptTemplate, data)
            loaded.append(str(prompt_file))

    return ModularConfig(
        runtime=runtime,
        llm=llm,
        agents=agents,
        access=access,
        prompts=prompts,
        loaded_files=loaded,
    )


def _nested_get(data: dict[str, Any], *keys: str) -> tuple[bool, Any]:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return False, None
        cur = cur[key]
    return True, cur


def yaml_to_settings_overrides(config_dir: Path | None = None) -> dict[str, Any]:
    """Map only explicitly present YAML keys into flat `Settings` field names.

    Validates every present file first so schema errors fail fast on startup.
    """
    base = resolve_config_dir(config_dir)
    if not base.is_dir():
        return {}

    overrides: dict[str, Any] = {}

    runtime_path = base / "runtime.yaml"
    if runtime_path.is_file():
        raw = _read_yaml_dict(runtime_path)
        parsed = _validate_section(runtime_path, RuntimeConfig, raw)
        if _nested_get(raw, "server", "auth_required")[0]:
            overrides["omni_auth_required"] = parsed.server.auth_required
        if _nested_get(raw, "server", "upload_max_mb")[0]:
            overrides["upload_max_bytes"] = parsed.server.upload_max_mb * 1_000_000
        if _nested_get(raw, "sql", "row_limit")[0]:
            overrides["sql_row_limit"] = parsed.sql.row_limit
        if _nested_get(raw, "sql", "timeout_seconds")[0]:
            overrides["sql_timeout_seconds"] = parsed.sql.timeout_seconds
        if _nested_get(raw, "worker", "heartbeat_ttl_seconds")[0]:
            overrides["worker_heartbeat_ttl_seconds"] = parsed.worker.heartbeat_ttl_seconds
        if _nested_get(raw, "egress", "allow_private_hosts")[0]:
            overrides["web_search_allow_private_hosts"] = parsed.egress.allow_private_hosts
        if _nested_get(raw, "egress", "fetch_timeout_seconds")[0]:
            overrides["fetch_timeout_seconds"] = parsed.egress.fetch_timeout_seconds

    llm_path = base / "llm.yaml"
    if llm_path.is_file():
        raw = _read_yaml_dict(llm_path)
        parsed_llm = _validate_section(llm_path, LlmConfig, raw)
        if _nested_get(raw, "models", "primary")[0]:
            overrides["llm_model"] = parsed_llm.models.primary
        if _nested_get(raw, "models", "embedding")[0]:
            overrides["embedding_model"] = parsed_llm.models.embedding
        if _nested_get(raw, "timeouts", "llm_seconds")[0]:
            overrides["llm_timeout_seconds"] = parsed_llm.timeouts.llm_seconds

    agents_path = base / "agents.yaml"
    if agents_path.is_file():
        _validate_section(agents_path, AgentsConfig, _read_yaml_dict(agents_path))

    access_path = base / "access.yaml"
    if access_path.is_file():
        raw = _read_yaml_dict(access_path)
        parsed_access = _validate_section(access_path, AccessConfig, raw)
        if _nested_get(raw, "roles", "oidc_group_map")[0]:
            group_map = parsed_access.roles.oidc_group_map
            if "admin" in group_map:
                overrides["omni_oidc_admin_groups"] = ",".join(group_map["admin"])
            if "approver" in group_map:
                overrides["omni_oidc_approver_groups"] = ",".join(group_map["approver"])
            if "analyst" in group_map:
                overrides["omni_oidc_analyst_groups"] = ",".join(group_map["analyst"])

    return overrides


class YamlConfigSettingsSource(PydanticBaseSettingsSource):
    """Pydantic settings source loading optional `config/*.yaml` files below `.env` precedence."""

    def __init__(self, settings_cls: type[BaseSettings]) -> None:
        super().__init__(settings_cls)

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        _ = (field, field_name)
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        if _DEFER_YAML_ERRORS.get():
            return {}
        return yaml_to_settings_overrides()


def find_legacy_env_keys(env_path: Path = Path(".env")) -> list[str]:
    """Return non-bootstrap variable names defined in `.env` (for deprecation warnings)."""
    if not env_path.is_file():
        return []
    legacy: list[str] = []
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if key and key not in ACCEPTED_BOOTSTRAP_ALIASES and key not in legacy:
            legacy.append(key)
    return legacy


def render_starter_configs(
    *,
    auth_required: bool = False,
    llm_primary: str = "qwen2.5:3b",
    llm_fast: str = "qwen2.5:3b",
    embedding_model: str = "nomic-embed-text",
    planner_template: str = "",
) -> dict[str, str]:
    """Return starter YAML contents keyed by path relative to `config/`."""
    auth_val = "true" if auth_required else "false"
    prompt_body = planner_template.strip() or (
        "You are Omni-BI, a careful business-intelligence analyst."
    )
    indented_prompt = "\n".join(f"  {line}" if line else "" for line in prompt_body.splitlines())
    return {
        "runtime.yaml": (
            "# Infrastructure & safety controls (Admin Only)\n"
            "server:\n"
            f"  auth_required: {auth_val}            # Impact: Requires login for all /v1/* routes (set true in prod)\n"
            "  upload_max_mb: 200             # Impact: Max file upload size per CSV/Parquet/PDF\n"
            "sql:\n"
            "  row_limit: 500                 # Impact: Max rows returned per LLM SQL query\n"
            "  timeout_seconds: 10            # Impact: Cancels runaway DuckDB queries\n"
            '  memory_limit: "1GB"            # Impact: Caps DuckDB RAM per API process\n'
            "worker:\n"
            "  concurrency: 3                 # Impact: Parallel ingestion/facet jobs in vernier-worker\n"
            "  heartbeat_ttl_seconds: 60      # Impact: /readyz fails if worker misses heartbeat longer than this\n"
            "egress:\n"
            "  allow_private_hosts: false     # Impact: Maps to WEB_SEARCH_ALLOW_PRIVATE_HOSTS (SSRF protection)\n"
            "  fetch_timeout_seconds: 15      # Impact: Max wait per web page fetch\n"
        ),
        "llm.yaml": (
            "# Dual-model routing, budgets & timeouts (Admin Only)\n"
            "models:\n"
            f'  primary: "{llm_primary}"          # Planning & Living Report synthesis (e.g. "openai/gpt-4o-mini")\n'
            f'  fast: "{llm_fast}"             # Ontology triples & thread compression (~60% cost savings)\n'
            f'  embedding: "{embedding_model}"   # Vector search indexing\n'
            "budgets:\n"
            "  default_project_monthly_tokens: 2000000  # Impact: Enforced in M14 when project hits monthly cap\n"
            "  warn_at_percent: 80                      # Impact: Shows amber budget warning pill\n"
            "timeouts:\n"
            "  llm_seconds: 120\n"
        ),
        "agents.yaml": (
            "# Harness & research behavior (Admin Only)\n"
            "research:\n"
            "  max_steps: 12                  # Impact: Hard cap on tool-loop iterations per turn\n"
            "  max_tool_calls: 24             # Impact: Hard cap on tool calls per turn\n"
            "  max_facets: 5                  # Impact: Breadth of parallel web angles planned per broad query\n"
            "  urls_per_facet: 3              # Impact: Max pages fetched per research angle\n"
            '  web_search_policy: "when_missing"  # Options: "always" | "when_missing" | "disabled"\n'
            "  mandatory_visual_fallback: true    # Impact: Guarantees >=1 ViewSpec/ReportBlock on every run\n"
            "ontology:\n"
            "  max_triples_per_batch: 8       # Impact: Keeps extraction accurate on small models\n"
            "  default_visible_nodes: 25      # Impact: Prevents graph hairballs in OntologyCanvas\n"
            "approvals:\n"
            "  require_hitl_for_actions: true # Impact: Forces Approver/Admin click before actions run\n"
        ),
        "access.yaml": (
            "# Users, OIDC & extension policy (Admin Only)\n"
            "roles:\n"
            '  default_new_user: "analyst"    # Options: "viewer" | "analyst"\n'
            "  oidc_group_map:\n"
            '    admin: ["vernier-admins"]\n'
            '    approver: ["vernier-approvers"]\n'
            '    analyst: ["vernier-analysts"]\n'
            "extensions:\n"
            "  allow_analyst_custom_packs: true   # Impact: Lets Analysts create project Research Packs\n"
            "  allow_analyst_mcp_servers: false   # Impact: Locks MCP server registration to Admins only\n"
        ),
        "prompts/planner.yaml": (
            'version: "1.0"\n'
            'description: "Core system prompt rules for the bounded Omni-BI analyst harness."\n'
            "template: |\n"
            f"{indented_prompt}\n"
        ),
    }
