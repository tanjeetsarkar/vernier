"""Canonical Pydantic v2 domain models (single source of truth for API, storage, and plugins).

The authoritative field reference lives in `docs/core_schemas_and_plugins_spec.md`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.acquisition_models import BlockedSource
from omni_bi.investigation_models import CanvasNode as CanvasNode
from omni_bi.investigation_models import EntityLink as EntityLink
from omni_bi.investigation_models import ResolutionJudgement as ResolutionJudgement
from omni_bi.investigation_models import Statement as Statement
from omni_bi.investigation_models import TransformResult as TransformResult
from omni_bi.learning_models import DecisionOutcomeStatus, SqlFailureKind
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.project_models import AdaptationRecord as AdaptationRecord
from omni_bi.project_models import Project as Project


def new_id(prefix: str) -> str:
    """Return a prefixed opaque identifier such as ``doc_3f2a...``."""
    return f"{prefix}_{uuid.uuid4().hex}"


def utcnow() -> datetime:
    return datetime.now(UTC)


# --- Stage 1 & 2: Data & Knowledge ---


class Document(BaseModel):
    id: str
    source_plugin: str
    source_uri: str
    title: str
    content_md: str
    content_hash: str
    published_at: datetime | None = None
    ingested_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class ColumnProfile(BaseModel):
    name: str
    dtype: str
    null_pct: float
    distinct_count: int
    min: str | None = None
    max: str | None = None
    sample_values: list[Any] = Field(default_factory=list)


class Dataset(BaseModel):
    id: str
    name: str
    source_plugin: str
    source_uri: str
    blob_hash: str
    row_count: int
    columns: list[ColumnProfile]
    ingested_at: datetime
    active_snapshot_path: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Entity(BaseModel):
    id: str
    name: str
    entity_type: str
    aliases: list[str] = Field(default_factory=list)
    source_doc_ids: list[str] = Field(default_factory=list)


class Edge(BaseModel):
    id: str
    source_entity_id: str
    target_entity_id: str
    relation: str
    evidence_doc_id: str
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)


class SearchHit(BaseModel):
    """One hybrid-search result. ``match`` tells which retriever found it."""

    doc_id: str
    title: str
    snippet: str
    source_uri: str
    published_at: datetime | None = None
    score: float
    match: Literal["lexical", "semantic", "both"]
    distance: float | None = None


# --- Stage 3: Harness ---


RunStatus = Literal["queued", "running", "awaiting_approval", "completed", "failed", "cancelled"]
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


class Thread(BaseModel):
    id: str
    project_id: str = DEFAULT_PROJECT_ID
    title: str
    created_at: datetime
    updated_at: datetime


class ThreadMemory(BaseModel):
    thread_id: str
    project_id: str = DEFAULT_PROJECT_ID
    rolling_summary: str = ""
    summarized_up_to_turn: int = 0
    updated_at: datetime


UncertaintyFlag = Literal[
    "partial_coverage",
    "source_blocked",
    "stale_source",
    "low_confidence",
    "unverified_claim",
]


class CitedPassage(BaseModel):
    """Verbatim evidence behind one [N] citation, captured from tool results (never the LLM)."""

    citation_index: int = Field(ge=1, description="1-based [N], by first mention in the answer")
    source_id: str
    source_title: str
    source_uri: str
    ingested_at: datetime
    excerpt: str = Field(description="Exact retrieved passage or SQL result snippet (redacted)")


class ExecutionProvenance(BaseModel):
    sql_queries: list[str] = Field(default_factory=list)
    rows_analyzed: int | None = None
    total_rows: int | None = None
    sampled: bool = False
    filters_applied: list[str] = Field(default_factory=list)
    passages: list[CitedPassage] = Field(default_factory=list)
    uncertainty_flags: list[UncertaintyFlag] = Field(default_factory=list)
    data_freshness: dict[str, datetime] = Field(default_factory=dict)


class Run(BaseModel):
    id: str
    thread_id: str
    project_id: str = DEFAULT_PROJECT_ID
    prompt: str
    status: RunStatus = "queued"
    steps_used: int = 0
    tokens_used: int = 0
    tool_calls_used: int = 0
    active_ms: int = 0
    final_answer: str | None = None
    error: str | None = None
    provenance: ExecutionProvenance | None = None
    created_at: datetime
    updated_at: datetime


EventType = Literal[
    "run_started",
    "sources_planned",
    "step_started",
    "step_completed",
    "thinking",
    "tool_call",
    "tool_result",
    "data_organized",
    "research_plan_ready",
    "facet_completed",
    "ontology_updated",
    "report_patched",
    "view_spec",
    "view_created",
    "approval_required",
    "approval_resolved",
    "run_resumed",
    "decision_created",
    "decision_outcome_recorded",
    "run_endorsed",
    "token_delta",
    "run_completed",
    "run_failed",
    "run_cancelled",
]

STREAM_CLOSING_EVENTS: frozenset[str] = frozenset(
    {"run_completed", "run_failed", "run_cancelled", "approval_required"}
)


class RunEvent(BaseModel):
    seq: int
    run_id: str
    event_type: EventType
    payload: dict[str, Any]
    created_at: datetime


# --- Public activity payloads (sanitized; never contain prompts, rows, or secrets) ---


class ActivityDetail(BaseModel):
    """One allowlisted, redacted key/value shown in an expandable timeline row."""

    label: str
    value: str


StepKind = Literal["routing", "probe", "llm", "tool", "action", "synthesis"]
StepStatus = Literal["ok", "error", "skipped", "cancelled"]


class StepStartedPayload(BaseModel):
    step_id: str
    kind: StepKind
    label: str


class StepCompletedPayload(BaseModel):
    step_id: str
    status: StepStatus
    summary: str
    details: list[ActivityDetail] = Field(default_factory=list)
    duration_ms: int = 0


SourceKind = Literal["dataset", "documents", "document", "web", "mcp"]


class SourceCandidate(BaseModel):
    """A place the harness considered looking, with the operational reason for its choice."""

    source_id: str
    kind: SourceKind
    name: str
    selected: bool
    reason: str
    score: float = 0.0


class SourcesPlannedPayload(BaseModel):
    step_id: str
    intents: list[str]
    candidates: list[SourceCandidate]


class ToolCallPayload(BaseModel):
    step_id: str
    tool: str
    label: str
    details: list[ActivityDetail] = Field(default_factory=list)


class ToolResultPayload(BaseModel):
    step_id: str
    tool: str
    ok: bool
    summary: str
    details: list[ActivityDetail] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    sql_failure: SqlFailureKind | None = None


class Citation(BaseModel):
    """Evidence reference resolved against sources actually observed in the run."""

    id: str
    kind: Literal["document", "dataset", "view", "decision"]
    title: str
    source_uri: str | None = None


# --- Stage 4: Declarative Visualizations ---


ViewKind = Literal[
    "chart",
    "table",
    "graph",
    "brief",
    "kpi_strip",
    "card_list",
    "ego_explorer",
    "anomaly_card",
    "comparison_matrix",
]


class ViewSpec(BaseModel):
    id: str
    run_id: str
    kind: ViewKind
    title: str
    spec: dict[str, Any]
    source_ids: list[str] = Field(default_factory=list)
    provenance: ExecutionProvenance | None = None
    created_at: datetime


# --- v0.2: Auto-digest & starter questions ---


class StarterQuestion(BaseModel):
    label: str = Field(max_length=65)
    prompt: str
    intent_hint: Literal["analytics", "research", "hybrid", "decision"] = "hybrid"


class SourceDigest(BaseModel):
    id: str
    source_id: str
    source_kind: Literal["dataset", "document"]
    headline: str
    bullets: list[str] = Field(min_length=1, max_length=4)
    headline_view: ViewSpec | None = None
    starter_questions: list[StarterQuestion] = Field(min_length=3, max_length=5)
    generated_by: Literal["deterministic", "llm"] = "deterministic"
    created_at: datetime


class StarterState(BaseModel):
    """What an empty thread shows: recent digests plus the best cross-source starter chips."""

    digests: list[SourceDigest] = Field(default_factory=list)
    starter_questions: list[StarterQuestion] = Field(default_factory=list)


# --- Stage 5: Decisions & HITL Approvals ---


class DecisionOption(BaseModel):
    label: str
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    estimated_impact: str | None = None


class Decision(BaseModel):
    id: str
    run_id: str
    project_id: str = DEFAULT_PROJECT_ID
    title: str
    recommendation: str
    rationale: str
    confidence: Literal["low", "medium", "high"]
    assumptions: list[str] = Field(default_factory=list)
    options: list[DecisionOption] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    created_at: datetime
    review_at: datetime | None = None
    outcome_status: DecisionOutcomeStatus = "pending"
    actual_outcome: str | None = None
    lessons_learned: str | None = None


ExecutionStatus = Literal["not_started", "running", "succeeded", "failed", "uncertain"]


class ApprovalRequest(BaseModel):
    id: str
    run_id: str
    action_plugin: str
    action_args: dict[str, Any]
    args_digest: str
    reason: str
    status: Literal["pending", "approved", "rejected"] = "pending"
    note: str | None = None
    execution_status: ExecutionStatus = "not_started"
    tool_call_id: str | None = None
    decided_at: datetime | None = None
    created_at: datetime


# --- API request models (strict) ---


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin: str
    project_id: str = DEFAULT_PROJECT_ID
    params: dict[str, Any] = Field(default_factory=dict)


class IngestResponse(BaseModel):
    plugin: str
    documents: list[Document] = Field(default_factory=list)
    datasets: list[Dataset] = Field(default_factory=list)
    skipped_duplicates: int = 0
    warnings: list[str] = Field(default_factory=list)
    digests: list[SourceDigest] = Field(default_factory=list)
    blocked_sources: list[BlockedSource] = Field(default_factory=list)


class CreateThreadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="Untitled investigation", max_length=200)
    project_id: str = DEFAULT_PROJECT_ID


class CreateRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=8_000)
    model_id: str | None = Field(default=None, max_length=200)


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=2_000)


# --- v0.2: Semantic layer (metrics, glossary, endorsed queries) ---


SemanticKind = Literal["metric", "glossary", "endorsed_query"]


class SemanticEntry(BaseModel):
    id: str
    project_id: str = DEFAULT_PROJECT_ID
    kind: SemanticKind
    name: str
    description: str
    dataset_name: str | None = None
    sql_expression: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    endorsed: bool = True
    source_run_id: str | None = None
    created_at: datetime
    updated_at: datetime


class SemanticEntryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SemanticKind
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    description: str = Field(min_length=1, max_length=2_000)
    dataset_name: str | None = Field(default=None, max_length=200)
    sql_expression: str | None = Field(default=None, max_length=8_000)
    synonyms: list[str] = Field(default_factory=list, max_length=20)
    endorsed: bool = True


class SemanticEntryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SemanticKind | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    description: str | None = Field(default=None, min_length=1, max_length=2_000)
    dataset_name: str | None = Field(default=None, max_length=200)
    sql_expression: str | None = Field(default=None, max_length=8_000)
    synonyms: list[str] | None = Field(default=None, max_length=20)
    endorsed: bool | None = None


class EndorseRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    description: str | None = Field(default=None, min_length=1, max_length=2_000)
    playbook_only: bool = False


class WorkspaceSettings(BaseModel):
    """User-controlled workspace policy (persisted in SQLite)."""

    model_config = ConfigDict(extra="forbid")

    web_search_enabled: bool = False


class WorkspaceStatus(BaseModel):
    settings: WorkspaceSettings
    web_search_configured: bool
    web_search_provider: str
    web_search_effective: bool
    llm_provider: str
    llm_model: str
    mcp_enabled: bool
    deployment_mode: Literal["hosted", "self_hosted"] = "self_hosted"
    llm_configured: bool = True
