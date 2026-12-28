"""Unified Core domain models for runtime-installed plugins, skills, commands, and subagents."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from vernier_contracts.skills import (
    HookSpec,
    PluginInstallRequest,
    PluginManifest,
    PluginReloadEvent,
    PluginSourceType,
    PluginStatus,
    ReloadAction,
    ScopeKind,
    SkillCommandSpec,
    SkillOrigin,
    SkillSpec,
    SkillStatus,
    SkillVersion,
    SubagentSpec,
    TrustTier,
)

__all__ = [
    "BundleValidationError",
    "HookSpec",
    "PluginBundleResult",
    "PluginInstallRequest",
    "PluginManifest",
    "PluginRecord",
    "PluginReloadEvent",
    "PluginRollbackRequest",
    "PluginSourceType",
    "PluginStatus",
    "PluginVersionHistoryEntry",
    "ReloadAction",
    "ScopeKind",
    "SkillCommandSpec",
    "SkillDiffResponse",
    "SkillOrigin",
    "SkillSpec",
    "SkillStatus",
    "SkillVersion",
    "SubagentSpec",
    "TrustTier",
]


class BundleValidationError(ValueError):
    """Raised when an uploaded or fetched plugin bundle fails hygiene or manifest checks."""


class PluginVersionHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    bundle_sha256: str = Field(min_length=64, max_length=64)
    installed_at: datetime
    installed_by: str = "system"


class PluginRecord(BaseModel):
    """Row model mirroring the migration `0010` `plugins` table."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    display_name: str = Field(min_length=1, max_length=120)
    source_type: PluginSourceType
    source_uri: str | None = None
    active_version: str = Field(min_length=1, max_length=64)
    active_sha256: str = Field(min_length=64, max_length=64)
    trust_tier: TrustTier
    status: PluginStatus = "draft"
    scope: ScopeKind = "project"
    project_id: str | None = None
    manifest: PluginManifest
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PluginBundleResult(BaseModel):
    """Parsed bundle output produced by `bundle_importer.py` prior to persistence."""

    model_config = ConfigDict(extra="forbid")

    plugin: PluginRecord
    skills: list[SkillSpec] = Field(default_factory=list)
    tarball_bytes: bytes
    bundle_sha256: str = Field(min_length=64, max_length=64)
    warnings: list[str] = Field(default_factory=list)


class PluginRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bundle_sha256: str = Field(min_length=64, max_length=64)


class SkillDiffResponse(BaseModel):
    """Unified diff and version history for a learned draft or pending plugin upgrade."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str
    skill_id: str
    origin: SkillOrigin
    status: PluginStatus
    base_md: str = ""
    proposed_md: str = ""
    unified_diff: str = ""
    trigger: str = ""
    evidence_run_ids: list[str] = Field(default_factory=list)
    versions: list[SkillVersion] = Field(default_factory=list)
