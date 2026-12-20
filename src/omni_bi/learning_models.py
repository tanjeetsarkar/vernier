"""Persisted lessons, playbooks, and the explicit user inputs that change them."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.project_models import AdaptationStatus

MemoryKind = Literal["sql_pattern", "judgment_rule", "calibration_lesson"]
SqlFailureKind = Literal["conversion", "binding", "syntax"]
DecisionOutcomeStatus = Literal["pending", "confirmed", "partial", "wrong"]
PlaybookStatus = Literal["draft", "active", "disabled"]
ReviewAction = Literal["approve", "dismiss", "rollback"]


class ProjectMemoryEntry(BaseModel):
    id: str
    project_id: str
    kind: MemoryKind
    title: str
    rule_text: str
    trigger_keywords: list[str] = Field(default_factory=list)
    evidence_run_ids: list[str] = Field(default_factory=list)
    origin: Literal["auto_learned", "user_approved", "user_authored"]
    status: AdaptationStatus = "active"
    hit_count: int = 0
    created_at: datetime
    updated_at: datetime


class PlaybookStep(BaseModel):
    step_index: int
    plugin_name: str
    purpose: str
    param_template: dict[str, Any] = Field(default_factory=dict)


class Playbook(BaseModel):
    id: str
    project_id: str
    name: str
    description: str
    trigger_pattern: str
    steps: list[PlaybookStep]
    source_run_id: str | None = None
    status: PlaybookStatus = "draft"
    times_used: int = 0
    created_at: datetime


class AdaptationApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    promote_global: bool = False


class DecisionOutcomeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    outcome_status: DecisionOutcomeStatus
    review_at: datetime | None = None
    actual_outcome: str | None = Field(default=None, max_length=4_000)
    lessons_learned: str | None = Field(default=None, max_length=2_000)


class PlaybookRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=80)
