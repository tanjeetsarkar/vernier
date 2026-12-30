"""`duckdb_sql`: read-only analytical SQL over registered datasets (row cap + timeout)."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import ActivityDetail
from omni_bi.plugins.protocols import PluginContext, ToolBase, ToolResult
from omni_bi.redact import redact_text
from omni_bi.store.base import SqlQueryError, SqlSecurityError, SqlTimeoutError


class DuckdbSqlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(
        description=(
            "One read-only DuckDB SELECT using exact dataset table names "
            "(no file reads or semicolons between statements)"
        )
    )
    purpose: str = Field(default="", max_length=200, description="What this query measures")


class DuckdbSqlTool(ToolBase):
    name = "duckdb_sql"
    description = (
        "Run one read-only DuckDB SELECT (no DDL/DML, file functions, or multiple statements) "
        "against registered dataset table names (not ds_* IDs) for exact numbers, totals, trends, "
        "and rankings. Aggregate in SQL because rows are capped (check `truncated`). Prefer "
        "TRY_CAST for uncertain types; cite the returned `datasets[].id` values."
    )
    InputSchema = DuckdbSqlInput
    activity_label = "Querying datasets with read-only SQL"

    def describe_call(self, params: DuckdbSqlInput) -> list[ActivityDetail]:
        details = [ActivityDetail(label="SQL", value=redact_text(params.sql, 600))]
        if params.purpose:
            details.append(ActivityDetail(label="Purpose", value=redact_text(params.purpose, 200)))
        return details

    async def execute(self, ctx: PluginContext, params: DuckdbSqlInput) -> ToolResult:
        try:
            result = await ctx.analytics.execute_readonly_sql(
                params.sql,
                row_limit=ctx.settings.sql_row_limit,
                timeout_seconds=ctx.settings.sql_timeout_seconds,
            )
        except SqlSecurityError as exc:
            return ToolResult(
                ok=False, error=f"rejected: {exc}", summary="Query rejected by SQL guard"
            )
        except SqlTimeoutError as exc:
            return ToolResult(ok=False, error=str(exc), summary="Query timed out")
        except SqlQueryError as exc:
            return ToolResult(
                ok=False, error=str(exc), summary="Query failed", sql_failure=exc.kind
            )
        referenced = [
            ds
            for ds in await ctx.store.list_datasets(project_id=ctx.project_id)
            if re.search(
                rf'(?<![\w"]){re.escape(ds.name)}(?![\w"])|"{re.escape(ds.name)}"', params.sql
            )
        ]
        data = {
            **result.model_dump(),
            "sql": params.sql,
            "snapshot_id": referenced[0].active_snapshot_path if referenced else None,
            "datasets": [
                {
                    "id": d.id,
                    "name": d.name,
                    "blob_hash": d.blob_hash,
                    "snapshot_id": d.active_snapshot_path,
                }
                for d in referenced
            ],
        }
        return ToolResult(
            ok=True,
            data=data,
            citations=[d.id for d in referenced],
            summary=f"{result.row_count} row(s){' (truncated)' if result.truncated else ''} from "
            f"{', '.join(d.name for d in referenced) or 'query'}",
            details=[
                ActivityDetail(label="Rows", value=str(result.row_count)),
                ActivityDetail(label="Columns", value=", ".join(result.columns)[:300]),
                ActivityDetail(
                    label="Datasets", value=", ".join(d.id for d in referenced) or "none"
                ),
            ],
        )


PLUGINS = [DuckdbSqlTool()]
