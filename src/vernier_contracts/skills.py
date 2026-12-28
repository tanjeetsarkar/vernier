"""Universal plugin and skill contracts matching migration `0010` (`plugins`, `skills`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TrustTier = Literal["tier_a_declarative", "tier_b_sandbox", "tier_c_mcp"]
PluginSourceType = Literal["git", "zip", "hub", "builtin", "learned"]
PluginStatus = Literal["draft", "active", "disabled", "deprecated"]
SkillOrigin = Literal["builtin", "installed", "learned"]
SkillStatus = Literal["draft", "active", "deprecated"]
ScopeKind = Literal["global", "project"]


class PluginManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    display_name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=64)
    description: str = ""
    source_type: PluginSourceType
    source_uri: str | None = None
    trust_tier: TrustTier
    skills: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    agents: list[str] = Field(default_factory=list)
    has_scripts: bool = False
    has_hooks: bool = False
    has_mcp: bool = False
    raw_manifest: dict[str, Any] = Field(default_factory=dict)


class SkillSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: str = Field(min_length=1, max_length=130)
    plugin_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=1024)
    version: str = Field(min_length=1, max_length=64)
    bundle_sha256: str = Field(min_length=64, max_length=64)
    allowed_tools: list[str] = Field(default_factory=list)
    has_scripts: bool = False
    has_hooks: bool = False
    origin: SkillOrigin = "installed"
    status: SkillStatus = "draft"
    scope: ScopeKind = "project"
    project_id: str | None = None
    skill_md: str = ""
    resources: list[str] = Field(default_factory=list)


class SkillVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_id: str
    version: str
    bundle_sha256: str
    status: SkillStatus
    updated_at: datetime


class SkillCommandSpec(BaseModel):
    """Slash-command template loaded from `commands/<name>.md`."""

    model_config = ConfigDict(extra="forbid")

    command_id: str = Field(min_length=1, max_length=130)
    plugin_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    argument_hint: str = ""
    template_md: str = ""


class SubagentSpec(BaseModel):
    """Bounded subagent template loaded from `agents/<name>.md`."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=130)
    plugin_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    allowed_tools: list[str] = Field(default_factory=list)
    system_prompt_md: str = ""


class HookSpec(BaseModel):
    """Lifecycle hook parsed from `hooks/hooks.json` (Tier B sandbox execution only)."""

    model_config = ConfigDict(extra="forbid")

    event: Literal["PreToolUse", "PostToolUse", "Stop", "SessionStart"]
    matcher: str = "*"
    command: str = Field(min_length=1, max_length=500)
    timeout_seconds: int = Field(default=15, ge=1, le=60)


ReloadAction = Literal["activated", "updated", "disabled", "rolled_back", "deleted"]


class PluginReloadEvent(BaseModel):
    """Broadcast message published on Redis Pub/Sub `vernier:control:plugins:reloaded`."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=64)
    bundle_sha256: str = Field(default="", max_length=64)
    version: str = ""
    status: PluginStatus
    action: ReloadAction
    ts: datetime


class PluginInstallRequest(BaseModel):
    """JSON body accepted by `POST /v1/plugins/install` for remote/hub sources."""

    model_config = ConfigDict(extra="forbid")

    source_type: Literal["zip", "git", "hub", "agentskills"] = "git"
    url_or_slug: str = Field(min_length=1, max_length=1000)
    ref: str = Field(default="main", min_length=1, max_length=128)
    scope: ScopeKind = "project"
    project_id: str | None = None
    auto_enable: bool = False
