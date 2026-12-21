"""`kpi_strip`: 1-6 headline numbers with delta pills, tone and an optional sparkline."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import KpiStripSpec


class KpiStripVisualizer:
    name = "kpi_strip_spec"
    kind = "kpi_strip"
    description = (
        "{items: [{label, value: str (e.g. '$1.42M'), raw_value?: num, delta_label?, "
        "status?: positive|negative|warning|neutral, sparkline?: [num], meaning?}]} (1-6 items)"
    )
    InputSchema = KpiStripSpec

    def build_spec(self, run_id: str, params: KpiStripSpec) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="kpi_strip",
            title="",
            spec=params.model_dump(mode="json"),
            created_at=utcnow(),
        )


PLUGINS = [KpiStripVisualizer()]
