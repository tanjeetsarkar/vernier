"""`create_view`: build any `ViewKind` ViewSpec through its registered Visualizer."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult, Visualizer


class CreateViewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(
        description=(
            "chart | table | graph | brief | kpi_strip | card_list | ego_explorer | "
            "anomaly_card | comparison_matrix"
        )
    )
    title: str = Field(max_length=200)
    params: dict[str, Any] = Field(
        description="Object containing only the selected kind's exact schema fields (no extra keys)"
    )

    @field_validator("params", mode="before")
    @classmethod
    def _coerce_json_params(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    pass
        return value
    source_ids: list[str] = Field(
        default_factory=list,
        description="Exact full ds_*/doc_* IDs observed in this run that support the view",
    )


class CreateViewTool(ToolBase):
    name = "create_view"
    InputSchema = CreateViewInput
    activity_label = "Building a visualization"
    description = "Create a visual for the user."

    def __init__(self, visualizers: dict[str, Visualizer] | None = None) -> None:
        self.visualizers: dict[str, Visualizer] = visualizers or {}

    def bind(self, visualizers: dict[str, Visualizer]) -> None:
        """Called by the registry so newly discovered visualizers become available."""
        self.visualizers = {v.kind: v for v in visualizers.values()}
        ordered = sorted(self.visualizers.values(), key=lambda v: v.kind)
        kinds = "; ".join(f"{v.kind}: {v.description}" for v in ordered)
        type(self).description = (
            "Create a visual from evidence already gathered (never invent values; run SQL/search "
            "first). Pass the kind's exact keys inside `params` (no extra keys) and exact "
            "observed `ds_*`/`doc_*` IDs in `source_ids`. Choose: kpi_strip (1-6 headlines), "
            "chart (use `rich_viz` to match slot `preferred_viz_types` such as waterfall, bullet, "
            "lollipop, sankey, treemap, sunburst, funnel, heatmap, boxplot, histogram, bubble, "
            "network_graph, geo_choropleth, geo_point_map, timeline_gantt, multi_line, stacked_bar, "
            "horizontal_bar, or standard bar/line/area/pie/scatter), table (ranked/raw rows), "
            "card_list (records), anomaly_card (outlier alert), comparison_matrix (2-6 options), "
            "ego_explorer (one entity's links), graph (network), or brief (cited narrative). "
            f"Schemas — {kinds}."
        )

    def describe_call(self, params: CreateViewInput) -> list[ActivityDetail]:
        return [
            ActivityDetail(label="Kind", value=params.kind),
            ActivityDetail(label="Title", value=params.title[:160]),
        ]

    async def execute(self, ctx: PluginContext, params: CreateViewInput) -> ToolResult:
        visualizer = self.visualizers.get(params.kind)
        if visualizer is None:
            return ToolResult(
                ok=False, error=f"unknown view kind {params.kind!r}", summary="Unknown view kind"
            )
        unobserved = [s for s in params.source_ids if s not in ctx.observed_ids]
        if unobserved:
            return ToolResult(
                ok=False,
                error=f"source_ids not observed in this run: {unobserved}",
                summary="View refused: unverified sources",
            )
        try:
            inputs = visualizer.InputSchema.model_validate(params.params)
        except ValidationError as exc:
            return ToolResult(
                ok=False, error=f"invalid params: {exc.errors()[:3]}", summary="Invalid view params"
            )
        view = visualizer.build_spec(ctx.run_id or "adhoc", inputs)
        view = view.model_copy(update={"title": params.title, "source_ids": params.source_ids})
        return ToolResult(
            ok=True,
            data={"view_id": view.id, "kind": view.kind, "title": view.title},
            view_spec=view,
            citations=[view.id],
            summary=f"Created {view.kind}: {view.title}",
            details=[ActivityDetail(label="Sources", value=", ".join(params.source_ids) or "none")],
        )


PLUGINS = [CreateViewTool()]
