"""`table`: columns + rows -> data grid spec."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ViewSpec, new_id, utcnow


class TableInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    columns: list[str] = Field(min_length=1)
    rows: list[list[Any]] = Field(max_length=500)


class TableVisualizer:
    name = "table_spec"
    kind = "table"
    description = (
        "{columns: [str], rows: [[value]] (each row matches columns length)} (max 500 rows)"
    )
    InputSchema = TableInput

    def build_spec(self, run_id: str, params: TableInput) -> ViewSpec:
        return ViewSpec(
            id=new_id("viz"),
            run_id=run_id,
            kind="table",
            title="",
            spec={"columns": params.columns, "rows": params.rows},
            created_at=utcnow(),
        )


PLUGINS = [TableVisualizer()]
