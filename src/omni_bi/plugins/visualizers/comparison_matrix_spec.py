"""`comparison_matrix`: 2-6 items compared attribute by attribute, in groups."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import ComparisonMatrixSpec


class ComparisonMatrixVisualizer:
    name = "comparison_matrix_spec"
    kind = "comparison_matrix"
    description = (
        "{entities: [str] (2-6), groups: [{group: str, rows: [{label: str, "
        "values: [str|num|bool|null] (len == entities), winner_idx?: 0-based int}]}]}"
    )
    InputSchema = ComparisonMatrixSpec

    def build_spec(self, run_id: str, params: ComparisonMatrixSpec) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="comparison_matrix",
            title="",
            spec=params.model_dump(mode="json"),
            created_at=utcnow(),
        )


PLUGINS = [ComparisonMatrixVisualizer()]
