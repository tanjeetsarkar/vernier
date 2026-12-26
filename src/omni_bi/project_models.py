"""Project and adaptation records shared by the API and metadata store."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_PROJECT_ID = "prj_default"
GLOBAL_PROJECT_ID = "global"

ProjectNameSource = Literal["default", "auto_derived", "user_renamed"]
ProjectStatus = Literal["active", "archived"]
ProjectSourceKind = Literal["document", "dataset"]
AdaptationStatus = Literal["active", "pending_approval", "rolled_back", "disabled"]
StageMode = Literal["report", "ontology", "data"]


class Project(BaseModel):
    id: str
    name: str = "Untitled Project"
    name_source: ProjectNameSource = "default"
    name_locked: bool = False
    goal_summary: str = ""
    domain_tags: list[str] = Field(default_factory=list)
    include_global_knowledge: bool = False
    status: ProjectStatus = "active"
    created_at: datetime
    updated_at: datetime


class ProjectSummary(Project):
    source_count: int = 0
    run_count: int = 0
    decision_count: int = 0


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=200)


class ProjectPatch(ProjectCreate):
    goal_summary: str | None = Field(default=None, max_length=400)
    include_global_knowledge: bool | None = None
    status: ProjectStatus | None = None


class ProjectSourceLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(pattern=r"^(?:doc|ds)_[a-zA-Z0-9_]+$")


class LinkedProjectSource(BaseModel):
    project_id: str
    source_id: str
    source_kind: ProjectSourceKind


class ProjectNameDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    goal_summary: str = Field(default="", max_length=400)
    domain_tags: list[str] = Field(default_factory=list, max_length=3)


class AdaptationRecord(BaseModel):
    id: str
    project_id: str
    scope: Literal["project", "global"] = "project"
    kind: Literal[
        "project_rename",
        "sql_pattern",
        "source_weight",
        "judgment_rule",
        "playbook_draft",
        "working_brief",
    ]
    summary: str
    target_id: str
    before_json: dict[str, Any] = Field(default_factory=dict)
    after_json: dict[str, Any] = Field(default_factory=dict)
    evidence_run_ids: list[str] = Field(default_factory=list)
    status: AdaptationStatus = "active"
    created_at: datetime
