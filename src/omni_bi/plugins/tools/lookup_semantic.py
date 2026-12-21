"""`lookup_semantic`: search the semantic layer (metrics, glossary, endorsed queries) by keyword."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.redact import redact_text
from omni_bi.semantic import search_entries


class LookupSemanticInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=1, max_length=200, description="Business term, metric name, or synonym"
    )
    kind: Literal["metric", "glossary", "endorsed_query"] | None = None
    limit: int = Field(default=8, ge=1, le=20)


class LookupSemanticTool(ToolBase):
    name = "lookup_semantic"
    description = (
        "Look up user-endorsed business definitions: metric formulas, glossary terms, and "
        "verified SQL queries, matched by name, synonym, or description. Use before inventing a "
        "formula when a term is missing or truncated in ENDORSED SEMANTIC LAYER."
    )
    InputSchema = LookupSemanticInput
    activity_label = "Looking up business definitions"

    def describe_call(self, params: LookupSemanticInput) -> list[ActivityDetail]:
        return [ActivityDetail(label="Query", value=redact_text(params.query, 200))]

    async def execute(self, ctx: PluginContext, params: LookupSemanticInput) -> ToolResult:
        entries = await ctx.store.list_semantic_entries(
            kind=params.kind,
            endorsed_only=True,
            project_id=ctx.project_id,
            include_global=ctx.include_global_knowledge,
        )
        found = search_entries(entries, params.query, params.limit)
        return ToolResult(
            ok=True,
            data={
                "entries": [
                    e.model_dump(
                        mode="json",
                        include={
                            "kind",
                            "name",
                            "description",
                            "dataset_name",
                            "sql_expression",
                            "synonyms",
                        },
                    )
                    for e in found
                ]
            },
            summary=f"{len(found)} matching definition(s)",
            details=[ActivityDetail(label=e.kind, value=e.name) for e in found],
        )


PLUGINS = [LookupSemanticTool()]
