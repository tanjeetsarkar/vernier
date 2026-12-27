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
