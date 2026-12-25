"""Core Pydantic models for Vernier v1.1 typed domain ontology and API responses."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class OntologyNode(BaseModel):
    node_id: str
    project_id: str
    label: str
    entity_type: str
    aliases: list[str] = Field(default_factory=list)
    summary: str = ""
    source_ids: list[str] = Field(default_factory=list)
    report_block_ids: list[str] = Field(default_factory=list)
    mention_count: int = 1
    updated_at: datetime


class OntologyEdge(BaseModel):
    edge_id: str
    project_id: str
    source_node_id: str
    target_node_id: str
    relation: str
    evidence_quote: str = ""
    source_id: str
    confidence: float = 0.85
    created_at: datetime


class ExtractedTriple(BaseModel):
    source: str
    source_type: str
    relation: str
    target: str
    target_type: str
    quote: str = ""


class CrossProjectLink(BaseModel):
    canonical_key: str
    node_id: str
    other_project_id: str
    other_project_name: str
    label: str
    entity_type: str


class OntologySubgraphResponse(BaseModel):
    project_id: str
    focal_node_id: str | None = None
    nodes: list[OntologyNode] = Field(default_factory=list)
    edges: list[OntologyEdge] = Field(default_factory=list)
    total_nodes: int = 0
    showing_count: int = 0
    cross_project_links: list[CrossProjectLink] = Field(default_factory=list)


class OntologyExpandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str | None = None


class OntologyExpandResponse(BaseModel):
    run_id: str
    thread_id: str
    node_id: str
    label: str
    status: str
