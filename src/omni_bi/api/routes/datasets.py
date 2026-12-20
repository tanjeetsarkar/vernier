"""`GET /v1/datasets` — registered DuckDB datasets with profiled schemas."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from omni_bi.api.deps import ProjectDep, ServicesDep
from omni_bi.models import Dataset

router = APIRouter(tags=["sources"])


@router.get("/datasets", response_model=list[Dataset])
async def list_datasets(services: ServicesDep, project: ProjectDep) -> list[Dataset]:
    return await services.store.list_datasets(project_id=project.id)


@router.get("/datasets/{ds_id}", response_model=Dataset)
async def get_dataset(ds_id: str, services: ServicesDep, project: ProjectDep) -> Dataset:
    ds = await services.store.get_dataset(ds_id, project_id=project.id)
    if ds is None:
        raise HTTPException(404, "dataset not found")
    return ds
