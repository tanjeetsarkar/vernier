"""`GET /v1/datasets` — registered DuckDB datasets with profiled schemas and row previews."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import Dataset
from omni_bi.store.base import SqlQueryError, SqlSecurityError, SqlTimeoutError
from omni_bi.store.duckdb_store import sanitize_table_name

router = APIRouter(tags=["sources"])


class DatasetPreview(BaseModel):
    dataset_id: str
    name: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    total_rows: int
    truncated: bool


@router.get("/datasets", response_model=list[Dataset])
async def list_datasets(services: ServicesDep, project: ProjectDep) -> list[Dataset]:
    return await services.store.list_datasets(project_id=project.id)


@router.get("/datasets/{ds_id}", response_model=Dataset)
async def get_dataset(ds_id: str, services: ServicesDep, project: ProjectDep) -> Dataset:
    ds = await services.store.get_dataset(ds_id, project_id=project.id)
    if ds is None:
        raise HTTPException(404, "dataset not found")
    return ds


@router.get("/datasets/{ds_id}/preview", response_model=DatasetPreview)
async def preview_dataset(
    ds_id: str,
    services: ServicesDep,
    project: ProjectDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DatasetPreview:
    """Return a bounded read-only sample from the dataset's active Silver Parquet snapshot."""
    ds = await services.store.get_dataset(ds_id, project_id=project.id)
    if ds is None:
        raise HTTPException(404, "dataset not found")
    table = sanitize_table_name(ds.name)
    ctx = services.context(
        project_id=project.id, include_global_knowledge=project.include_global_knowledge
    )
    try:
        result = await ctx.analytics.execute_readonly_sql(
            f'SELECT * FROM "{table}" LIMIT {limit}',
            row_limit=limit,
            timeout_seconds=services.settings.sql_timeout_seconds,
        )
    except (SqlQueryError, SqlSecurityError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except SqlTimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    return DatasetPreview(
        dataset_id=ds.id,
        name=ds.name,
        columns=result.columns,
        rows=result.rows,
        row_count=result.row_count,
        total_rows=ds.row_count,
        truncated=result.truncated or ds.row_count > result.row_count,
    )
