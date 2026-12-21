"""`anomaly_card`: an alert with its explanation, observed vs expected and a follow-up chip."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import AnomalyCardSpec


class AnomalyCardVisualizer:
    name = "anomaly_card_spec"
    kind = "anomaly_card"
    description = (
        "{headline, explanation, severity?: info|warning|critical, metric_label?, "
        "observed_value?: str, expected_range?: str, sparkline?: [num], suggested_prompt?}"
    )
    InputSchema = AnomalyCardSpec

    def build_spec(self, run_id: str, params: AnomalyCardSpec) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="anomaly_card",
            title="",
            spec=params.model_dump(mode="json"),
            created_at=utcnow(),
        )


PLUGINS = [AnomalyCardVisualizer()]
