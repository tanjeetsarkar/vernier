"""Typed `ViewSpec.spec` payloads for the mobile-first v0.2 view kinds.

Each model is the input schema of its visualizer plugin, so a view is validated before it is
persisted. They are re-exported from `omni_bi.models`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Tone = Literal["positive", "negative", "warning", "neutral"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KpiItem(_Strict):
    label: str = Field(max_length=80)
    value: str = Field(max_length=40, description='Pre-formatted display string, e.g. "$1.42M"')
    raw_value: float | None = None
    delta_label: str | None = Field(default=None, max_length=60)
    status: Tone = "neutral"
    sparkline: list[float] = Field(default_factory=list, max_length=200)
    meaning: str | None = Field(default=None, max_length=200)


class KpiStripSpec(_Strict):
    items: list[KpiItem] = Field(min_length=1, max_length=6)


class CardListItem(_Strict):
    id: str = Field(max_length=200)
    title: str = Field(max_length=200)
    subtitle: str | None = Field(default=None, max_length=200)
    status_label: str | None = Field(default=None, max_length=40)
    status_tone: Tone = "neutral"
    primary_fields: dict[str, str] = Field(
        default_factory=dict, description="Up to 3 label → value pairs shown on the card"
    )
    detail_fields: dict[str, Any] = Field(
        default_factory=dict, description="Everything else, shown when the card is opened"
    )
    source_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _max_three_primary(self) -> CardListItem:
        if len(self.primary_fields) > 3:
            raise ValueError("primary_fields holds at most 3 entries; move the rest to detail")
        return self


class CardListSpec(_Strict):
    items: list[CardListItem] = Field(min_length=1, max_length=200)
    allow_table_toggle: bool = True

    @model_validator(mode="after")
    def _unique_ids(self) -> CardListSpec:
        if len({i.id for i in self.items}) != len(self.items):
            raise ValueError("card ids must be unique")
        return self


class EgoNeighbor(_Strict):
    entity_id: str = Field(max_length=200)
    name: str = Field(max_length=200)
    entity_type: str = Field(default="entity", max_length=60)
    relation: str = Field(max_length=80)
    direction: Literal["outbound", "inbound"] = "outbound"
    evidence_doc_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class EgoExplorerSpec(_Strict):
    focal_entity_id: str = Field(max_length=200)
    focal_name: str = Field(max_length=200)
    focal_type: str = Field(default="entity", max_length=60)
    focal_summary: str | None = Field(default=None, max_length=600)
    neighbors: list[EgoNeighbor] = Field(default_factory=list, max_length=100)


class AnomalyCardSpec(_Strict):
    headline: str = Field(max_length=160)
    explanation: str = Field(max_length=1000, description="Plain-language cause or context")
    severity: Literal["info", "warning", "critical"] = "warning"
    metric_label: str | None = Field(default=None, max_length=80)
    observed_value: str | None = Field(default=None, max_length=40)
    expected_range: str | None = Field(default=None, max_length=60)
    sparkline: list[float] = Field(default_factory=list, max_length=200)
    suggested_prompt: str | None = Field(
        default=None, max_length=300, description="One-tap follow-up question"
    )


class ComparisonRow(_Strict):
    label: str = Field(max_length=120)
    values: list[str | float | int | bool | None]
    winner_idx: int | None = Field(default=None, ge=0)


class ComparisonGroup(_Strict):
    group: str = Field(max_length=80)
    rows: list[ComparisonRow] = Field(min_length=1, max_length=50)


class ComparisonMatrixSpec(_Strict):
    entities: list[str] = Field(min_length=2, max_length=6, description="The items compared")
    groups: list[ComparisonGroup] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _symmetric(self) -> ComparisonMatrixSpec:
        width = len(self.entities)
        for group in self.groups:
            for row in group.rows:
                if len(row.values) != width:
                    raise ValueError(
                        f"row {row.label!r} has {len(row.values)} values; expected {width}"
                    )
                if row.winner_idx is not None and row.winner_idx >= width:
                    raise ValueError(f"row {row.label!r}: winner_idx out of range")
        return self
