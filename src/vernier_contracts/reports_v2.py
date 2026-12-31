"""Shared v2.1 Phase 3 contracts for ReportBlueprints, RichVizSpecs, and Version Diffs.

Pure Pydantic with zero imports from `omni_bi` or `vernier_harness` so both Core and
slim Harness container images share exact wire contracts.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VizType = Literal[
    "line",
    "multi_line",
    "area",
    "stacked_area",
    "step_line",
    "bar",
    "grouped_bar",
    "stacked_bar",
    "horizontal_bar",
    "lollipop",
    "bullet",
    "treemap",
    "sunburst",
    "sankey",
    "waterfall",
    "funnel",
    "scatter",
    "bubble",
    "heatmap",
    "boxplot",
    "histogram",
    "network_graph",
    "geo_choropleth",
    "geo_point_map",
    "timeline_gantt",
    "kpi_sparkline_grid",
    "comparison_matrix",
]

ALL_VIZ_TYPES: tuple[str, ...] = get_args(VizType)

MergePolicy = Literal["merge_in_place", "append_subpoint", "replace"]
SlotStatus = Literal["empty", "populated", "updated"]
DiffChangeType = Literal["added", "updated", "removed", "locked_suggestion"]
SuggestionStatus = Literal["applied", "pending", "dismissed"]
TriggerReason = Literal["user_run", "watch", "batch", "manual_edit"]


class RichVizSpec(BaseModel):
    """Structured multi-chart visualization spec rendered natively by `RichChartRenderer.tsx`."""

    model_config = ConfigDict(extra="forbid")

    viz_id: str = Field(min_length=1, max_length=80)
    viz_type: VizType
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    data: list[dict[str, Any]] = Field(default_factory=list)
    encoding: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)
    backing_sql: str | None = None
    snapshot_id: str | None = None
    source_ids: list[str] = Field(default_factory=list)


class SectionSlot(BaseModel):
    """Canonical slot definition inside a Living Report's `ReportBlueprint`."""

    model_config = ConfigDict(extra="forbid")

    slot_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    title: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1, max_length=500)
    order: int = Field(ge=0)
    allowed_block_kinds: list[str] = Field(
        default_factory=lambda: ["narrative_section", "chart", "kpi_strip"]
    )
    preferred_viz_types: list[VizType] = Field(default_factory=list)
    merge_policy: MergePolicy = "merge_in_place"
    locked: bool = False
    status: SlotStatus = "empty"
    summary: str = Field(default="", max_length=400)
    updated_in_version: int = Field(default=0, ge=0)


class BlueprintEvolutionPatch(BaseModel):
    """Bounded mutation to a `ReportBlueprint` emitted during routing."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["add_slot", "rename_slot", "reorder_slots", "consolidate_slots"]
    slot: SectionSlot | None = None
    target_slot_id: str | None = None
    source_slot_ids: list[str] = Field(default_factory=list)
    new_title: str | None = Field(default=None, max_length=120)
    order_ids: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1, max_length=400)


class ReportBlueprint(BaseModel):
    """Canonical, evolving Table of Contents and slot schema governing a `LivingReport`."""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    project_id: str
    title: str = "Living Brief"
    pack_id: str = "general"
    version: int = Field(default=1, ge=1)
    max_slots: int = Field(default=10, ge=4, le=20)
    slots: list[SectionSlot] = Field(default_factory=list)
    evolution_log: list[dict[str, Any]] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReportBlueprintUpdateRequest(BaseModel):
    """User-submitted blueprint update (`PUT /v1/projects/{id}/report/blueprint`)."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=160)
    max_slots: int | None = Field(default=None, ge=4, le=20)
    slots: list[SectionSlot] = Field(min_length=1)

    @field_validator("slots")
    @classmethod
    def unique_slot_ids(cls, value: list[SectionSlot]) -> list[SectionSlot]:
        seen: set[str] = set()
        for slot in value:
            if slot.slot_id in seen:
                raise ValueError(f"duplicate slot_id '{slot.slot_id}'")
            seen.add(slot.slot_id)
        return value

    @model_validator(mode="after")
    def validate_cap(self) -> ReportBlueprintUpdateRequest:
        if self.max_slots is not None and len(self.slots) > self.max_slots:
            raise ValueError(
                f"blueprint has {len(self.slots)} slots, exceeding max_slots={self.max_slots}"
            )
        return self


class BlockDiff(BaseModel):
    """Structured diff record for one section/block across two report versions."""

    model_config = ConfigDict(extra="forbid")

    slot_id: str
    block_id: str
    title: str
    change_type: DiffChangeType
    before_excerpt: str | None = None
    after_excerpt: str | None = None
    kpi_deltas: list[dict[str, Any]] = Field(default_factory=list)
    new_source_ids: list[str] = Field(default_factory=list)
    proposed_payload: dict[str, Any] | None = None
    proposed_rich_viz: list[RichVizSpec] = Field(default_factory=list)
    why_changed: str = Field(default="", max_length=400)
    status: SuggestionStatus = "applied"


class ReportVersionDiff(BaseModel):
    """Complete 'What Changed & Why' record between two report versions."""

    model_config = ConfigDict(extra="forbid")

    id: str
    report_id: str
    from_version: int = Field(ge=0)
    to_version: int = Field(ge=1)
    run_id: str | None = None
    trigger_reason: TriggerReason = "user_run"
    summary: str
    block_diffs: list[BlockDiff] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SlotUpdateProposal(BaseModel):
    """Harness Stage-B output targeting one canonical slot."""

    model_config = ConfigDict(extra="forbid")

    slot_id: str
    op: Literal["merge_into_slot", "append_subpoint", "replace"] = "merge_into_slot"
    block_kind: str = "narrative_section"
    title: str | None = Field(default=None, max_length=160)
    markdown: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    rich_viz_specs: list[RichVizSpec] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    why_changed: str = Field(default="", max_length=400)


class ReportReconciliationBundle(BaseModel):
    """Wire payload emitted by `vernier-harness` onto `RunCommitRequest`."""

    model_config = ConfigDict(extra="forbid")

    slot_updates: list[SlotUpdateProposal] = Field(default_factory=list)
    evolution_patches: list[BlueprintEvolutionPatch] = Field(default_factory=list)
    block_diffs: list[BlockDiff] = Field(default_factory=list)
    trigger_reason: TriggerReason = "user_run"
