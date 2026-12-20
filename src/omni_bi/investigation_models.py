"""Typed investigative evidence, project board state, and asynchronous transform contracts."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EntitySchema = Literal[
    "Person", "Organization", "Facility", "Asset", "Domain", "Media", "Event", "Document", "Claim"
]
SourceReliability = Literal["A", "B", "C", "D", "E", "F"]
OpinionState = Literal["unreviewed", "corroborated", "contested", "disputed", "retracted"]
EpistemicStatus = Literal["verified", "inferred", "co_occurrence", "contradiction"]
JudgementDecision = Literal["POSITIVE", "NEGATIVE", "UNSURE"]
NodeState = Literal["normal", "paywall", "blocked", "loading"]
JobStatus = Literal["queued", "running", "completed", "failed"]
TransformEventType = Literal[
    "transform_queued", "transform_running", "transform_completed", "transform_failed"
]
EvidenceHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=250)]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EntityFields(EvidenceModel):
    schema_type: EntitySchema
    primary_name: str = Field(min_length=1, max_length=300)
    identifiers: dict[Identifier, Identifier] = Field(default_factory=dict, max_length=30)
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    source_document_id: str | None = Field(default=None, max_length=80)


class EntityCandidate(EntityFields):
    id: str = Field(min_length=1, max_length=80)


class CanonicalEntity(EntityCandidate):
    thumbnail_blob_hash: EvidenceHash | None = None
    created_at: datetime
    updated_at: datetime


class Statement(EvidenceModel):
    id: str = Field(min_length=1, max_length=80)
    entity_id: str = Field(min_length=1, max_length=80)
    prop: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=10_000)
    original_value: str | None = Field(default=None, max_length=10_000)
    source_dataset: str = Field(min_length=1, max_length=250)
    snapshot_sha256: EvidenceHash | None = None
    confidence: int = Field(ge=0, le=100, default=75)
    source_reliability: SourceReliability = "C"
    opinion_state: OpinionState = "unreviewed"
    first_seen: datetime
    last_seen: datetime
    external: bool = False


class StatementInput(EvidenceModel):
    prop: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=10_000)


class ResolutionCandidate(EvidenceModel):
    entity_id: str
    score: float
    reason: str


class EntityLink(EvidenceModel):
    id: str = Field(min_length=1, max_length=80)
    source_entity_id: str
    target_entity_id: str
    relation: str = Field(min_length=1, max_length=100)
    epistemic_status: EpistemicStatus = "inferred"
    start_date: str | None = None
    end_date: str | None = None
    role_metadata: dict[str, Any] = Field(default_factory=dict)
    statement_ids: list[str] = Field(default_factory=list)
    confidence: int = Field(ge=0, le=100, default=75)


class LinkInput(EvidenceModel):
    source_entity_id: str
    target_entity_id: str
    relation: str = Field(min_length=1, max_length=100, pattern=r"\S")
    epistemic_status: Literal["inferred", "co_occurrence"] = "inferred"


class JudgementInput(EvidenceModel):
    entity_a: str
    entity_b: str
    decision: JudgementDecision
    reason: str = Field(default="", max_length=1000)


class ResolutionJudgement(JudgementInput):
    decided_at: datetime
    automatic: bool = False


class CanvasNode(EvidenceModel):
    project_id: str
    entity_id: str
    node_kind: EntitySchema
    x: float = Field(default=0.0, allow_inf_nan=False)
    y: float = Field(default=0.0, allow_inf_nan=False)
    pinned: bool = False
    collapsed: bool = False
    group_id: str | None = None
    ui_state: NodeState = "normal"
    ui_meta: dict[str, Any] = Field(default_factory=dict)


class NodePosition(EvidenceModel):
    entity_id: str
    x: float | None = Field(default=None, allow_inf_nan=False)
    y: float | None = Field(default=None, allow_inf_nan=False)
    pinned: bool | None = None
    collapsed: bool | None = None
    group_id: str | None = None


class CanvasPatch(EvidenceModel):
    nodes: list[NodePosition] = Field(max_length=250)


class CanvasView(EvidenceModel):
    nodes: list[CanvasNode]
    entities: list[CanonicalEntity]
    links: list[EntityLink]
    judgements: list[ResolutionJudgement]
    contested_entity_ids: list[str]
    resolution_groups: dict[str, str]
    evidence_dates: dict[str, datetime] = Field(default_factory=dict)


class RawSnapshot(EvidenceModel):
    sha256: EvidenceHash
    url: str
    status: int
    mime: str


class TransformResult(EvidenceModel):
    entities: list[EntityCandidate] = Field(default_factory=list, max_length=250)
    statements: list[Statement] = Field(default_factory=list, max_length=1000)
    links: list[EntityLink] = Field(default_factory=list, max_length=1000)
    raw_snapshots: list[RawSnapshot] = Field(default_factory=list, max_length=50)
    ui_messages: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    blocked_source_ids: list[str] = Field(default_factory=list, max_length=20)


class TransformRequest(EvidenceModel):
    entity_id: str = Field(min_length=1, max_length=80)
    plugin_name: str = Field(min_length=1, max_length=100)
    params: dict[str, Any] = Field(default_factory=dict, max_length=20)


class TransformJob(EvidenceModel):
    id: str
    project_id: str
    entity_id: str
    plugin_name: str
    params_hash: str
    status: JobStatus
    result_count: int = 0
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    cache_hit: bool = False
    result: TransformResult | None = None


class TransformEvent(EvidenceModel):
    seq: int
    event: TransformEventType
    job: TransformJob
