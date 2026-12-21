"""`card_list`: records as tappable cards (title, status pill, up to 3 fields, details)."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import CardListSpec


class CardListVisualizer:
    name = "card_list_spec"
    kind = "card_list"
    description = (
        "{items: [{id (unique), title, subtitle?, status_label?, "
        "status_tone?: positive|negative|warning|neutral, "
        "primary_fields?: {label: str} (max 3), detail_fields?: {label: value}, "
        "source_ids?: [str]}], allow_table_toggle?: bool} (1-200 items)"
    )
    InputSchema = CardListSpec

    def build_spec(self, run_id: str, params: CardListSpec) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="card_list",
            title="",
            spec=params.model_dump(mode="json"),
            created_at=utcnow(),
        )


PLUGINS = [CardListVisualizer()]
