"""`chart`: categories + numeric series -> ECharts option."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ViewSpec, new_id, utcnow
from vernier_contracts.reports_v2 import RichVizSpec


class Series(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    values: list[float | None]


class ChartInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chart_type: Literal["bar", "line", "area", "pie", "scatter"] = "bar"
    categories: list[str] = Field(default_factory=list, description="X-axis labels (or pie slice names)")
    series: list[Series] = Field(default_factory=list)
    x_label: str = ""
    y_label: str = ""
    rich_viz: RichVizSpec | None = None


class ChartVisualizer:
    name = "chart_spec"
    kind = "chart"
    description = (
        "{chart_type?: bar|line|area|pie|scatter, categories?: [str], "
        "series?: [{name: str, values: [num|null]}], x_label?: str, y_label?: str, "
        "rich_viz?: {viz_id, viz_type: line|multi_line|area|stacked_area|step_line|bar|"
        "grouped_bar|stacked_bar|horizontal_bar|lollipop|bullet|treemap|sunburst|sankey|"
        "waterfall|funnel|scatter|bubble|heatmap|boxplot|histogram|network_graph|"
        "geo_choropleth|geo_point_map|timeline_gantt|kpi_sparkline_grid|comparison_matrix, "
        "title, data: [{...}], encoding?: {...}, options?: {...}, backing_sql?, snapshot_id?, source_ids}}"
    )
    InputSchema = ChartInput

    def build_spec(self, run_id: str, params: ChartInput) -> ViewSpec:
        if params.rich_viz is not None:
            return ViewSpec(
                id=new_id("viz"),
                run_id=run_id,
                kind="chart",
                title=params.rich_viz.title,
                spec={"rich_viz": params.rich_viz.model_dump(mode="json")},
                source_ids=list(params.rich_viz.source_ids),
                created_at=utcnow(),
            )
        if not params.series:
            raise ValueError("chart_spec requires either `series` or `rich_viz`")
        if params.chart_type == "pie":
            first = params.series[0]
            series = [
                {
                    "type": "pie",
                    "name": first.name,
                    "radius": "65%",
                    "data": [
                        {"name": c, "value": v}
                        for c, v in zip(params.categories, first.values, strict=False)
                    ],
                }
            ]
            option: dict[str, object] = {
                "tooltip": {"trigger": "item"},
                "legend": {},
                "series": series,
            }
        else:
            etype = "line" if params.chart_type == "area" else params.chart_type
            option = {
                "tooltip": {"trigger": "axis"},
                "legend": {},
                "xAxis": {"type": "category", "data": params.categories, "name": params.x_label},
                "yAxis": {"type": "value", "name": params.y_label},
                "series": [
                    {
                        "type": etype,
                        "name": s.name,
                        "data": s.values,
                        **({"areaStyle": {}} if params.chart_type == "area" else {}),
                    }
                    for s in params.series
                ],
            }
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="chart",
            title="",
            spec=option,
            created_at=utcnow(),
        )


PLUGINS = [ChartVisualizer()]
