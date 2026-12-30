"""Pydantic models for Vernier v1.1 Living Multi-Block Reports and incremental patches."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vernier_contracts.reports_v2 import RichVizSpec


class BlockKind(StrEnum):
    EXECUTIVE_SUMMARY = "executive_summary"
    KPI_STRIP = "kpi_strip"
    COMPARISON_MATRIX = "comparison_matrix"
    CHART = "chart"
    PROS_CONS = "pros_cons"
    NARRATIVE_SECTION = "narrative_section"
    ONTOLOGY_SNAPSHOT = "ontology_snapshot"


class ReportBlock(BaseModel):
    block_id: str
    kind: BlockKind
    title: str
    order: int
    slot_id: str | None = None
    locked: bool = False
    payload: dict[str, Any] = Field(default_factory=dict)
    rich_viz_specs: list[RichVizSpec] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    updated_in_version: int = 1


class BlockProvenanceResponse(BaseModel):
    block_id: str
    slot_id: str | None = None
    title: str
    source_ids: list[str] = Field(default_factory=list)
    sql_queries: list[str] = Field(default_factory=list)
    snapshots: list[dict[str, Any]] = Field(default_factory=list)
    documents: list[dict[str, Any]] = Field(default_factory=list)
    rich_viz_backing: list[dict[str, Any]] = Field(default_factory=list)
    passages: list[dict[str, Any]] = Field(default_factory=list)
    version_runs: list[dict[str, Any]] = Field(default_factory=list)


class LivingReport(BaseModel):
    report_id: str
    project_id: str
    title: str
    subject: str
    pack_id: str = "general"
    version: int = 1
    covered_facets: list[str] = Field(default_factory=list)
    blocks: list[ReportBlock] = Field(default_factory=list)
    updated_at: datetime


class ReportPatch(BaseModel):
    op: Literal["append_block", "update_block", "upsert_matrix_row", "remove_block"]
    block_id: str
    kind: BlockKind | None = None
    title: str | None = None
    payload: dict[str, Any] | None = None
    source_ids: list[str] = Field(default_factory=list)


class ReportVersionSummary(BaseModel):
    report_id: str
    version: int
    changed_block_ids: list[str] = Field(default_factory=list)
    patch_summary: list[dict[str, Any]] = Field(default_factory=list)
    run_id: str | None = None
    created_at: datetime


class ReportPatchResult(BaseModel):
    report: LivingReport
    changed_block_ids: list[str] = Field(default_factory=list)
    applied_patches: list[ReportPatch] = Field(default_factory=list)


class ReportExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pdf", "docx", "markdown", "html"]
    version: int | None = Field(default=None, ge=1)
    include_fact_check_appendix: bool = True
