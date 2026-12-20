"""`card_list`: records as tappable cards (title, status pill, up to 3 fields, details)."""

from __future__ import annotations

from omni_bi.models import ViewSpec, new_id, utcnow
from omni_bi.view_models import CardListSpec


class CardListVisualizer:
    name = "card_list_spec"
    kind = "card_list"
    description = (
        "{items: [{id, title, subtitle?, status_label?, status_tone?, "
        "primary_fields: {label: value} (max 3), detail_fields?: {label: value}, "
        "source_ids?}], allow_table_toggle?: bool} (max 200 items)"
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
