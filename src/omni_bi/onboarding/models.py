"""Pydantic models for v2.1 curated beachhead Starter Packs & hosted-first onboarding."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StarterSampleFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alias: str
    filename: str
    kind: str  # "csv" | "pdf"
    title: str


class StarterPlaybookRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    description: str


class StarterPackManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str
    name: str
    tagline: str
    description: str
    persona: str
    default_project_name: str
    report_title: str
    report_subject: str
    trigger_keywords: list[str] = Field(default_factory=list)
    default_facets: list[str] = Field(default_factory=list)
    entity_types: list[str] = Field(default_factory=list)
    relation_types: list[str] = Field(default_factory=list)
    sample_files: list[StarterSampleFile] = Field(default_factory=list)
    playbooks: list[StarterPlaybookRef] = Field(default_factory=list)
    suggested_prompts: list[str] = Field(default_factory=list)


class StarterPackSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pack_id: str
    name: str
    tagline: str
    description: str
    persona: str
    sample_files: list[str] = Field(default_factory=list)
    playbook_names: list[str] = Field(default_factory=list)
    slot_count: int = 0
    suggested_prompts: list[str] = Field(default_factory=list)


class StarterPackLaunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_name: str | None = Field(default=None, max_length=120)


class StarterPackLaunchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    project_name: str
    pack_id: str
    report_id: str
    dataset_ids: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list)
    playbook_ids: list[str] = Field(default_factory=list)
    suggested_prompts: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0


class LoadedStarterBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: StarterPackManifest
    blueprint_slots: list[dict[str, Any]]
    seed_report: dict[str, Any]
    seed_ontology: dict[str, Any]
    playbook_files: dict[str, str]  # slug -> SKILL.md text
