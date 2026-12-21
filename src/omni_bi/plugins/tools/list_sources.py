"""`list_sources`: what datasets (with column profiles) and documents exist in the workspace."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult


class ListSourcesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_documents: bool = True
    document_limit: int = Field(default=15, ge=0, le=100)


class ListSourcesTool(ToolBase):
    name = "list_sources"
    description = (
        "List registered datasets (ids, table names, row counts, columns, types, min/max, up to 3 "
        "sample values) and recent document titles/IDs. Use when unsure what sources exist or to "
        "check column ranges before querying."
    )
    InputSchema = ListSourcesInput
    activity_label = "Listing workspace sources"

    async def execute(self, ctx: PluginContext, params: ListSourcesInput) -> ToolResult:
        datasets = await ctx.store.list_datasets(project_id=ctx.project_id)
        docs = (
            await ctx.store.list_documents(limit=params.document_limit, project_id=ctx.project_id)
            if params.include_documents
            else []
        )
        total_docs = await ctx.store.count_documents(project_id=ctx.project_id)
        data = {
            "datasets": [
                {
                    "id": d.id,
                    "name": d.name,
                    "row_count": d.row_count,
                    "source_uri": d.source_uri,
                    "columns": [
                        {
                            "name": c.name,
                            "type": c.dtype,
                            "min": c.min,
                            "max": c.max,
                            "samples": c.sample_values[:3],
                        }
                        for c in d.columns
                    ],
                }
                for d in datasets
            ],
            "documents": [
                {
                    "id": d.id,
                    "title": d.title,
                    "source_uri": d.source_uri,
                    "published_at": d.published_at.isoformat() if d.published_at else None,
                }
                for d in docs
            ],
            "document_count": total_docs,
        }
        return ToolResult(
            ok=True,
            data=data,
            summary=f"{len(datasets)} dataset(s) and {total_docs} document(s) available",
            details=[
                ActivityDetail(
                    label="Datasets", value=", ".join(d.name for d in datasets) or "none"
                )
            ],
        )


PLUGINS = [ListSourcesTool()]
