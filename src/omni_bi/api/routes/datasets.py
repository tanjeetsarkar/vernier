"""`GET /v1/datasets` — registered DuckDB datasets with profiled schemas."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from omni_bi.api.deps import ServicesDep
from omni_bi.models import Dataset

router = APIRouter(tags=["sources"])


@router.get("/datasets", response_model=list[Dataset])
async def list_datasets(services: ServicesDep) -> list[Dataset]:
    return await services.store.list_datasets()


@router.get("/datasets/{ds_id}", response_model=Dataset)
async def get_dataset(ds_id: str, services: ServicesDep) -> Dataset:
    ds = await services.store.get_dataset(ds_id)
    if ds is None:
        raise HTTPException(404, "dataset not found")
    return ds
