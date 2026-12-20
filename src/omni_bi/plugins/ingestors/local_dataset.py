"""`local_dataset`: register a CSV/Parquet/JSON file as a profiled DuckDB table."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import Dataset, new_id, utcnow
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.store.duckdb_store import sanitize_table_name

FORMATS = {
    ".csv": "csv",
    ".tsv": "csv",
    ".parquet": "parquet",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
}


class LocalDatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="Path to a local CSV, Parquet, or JSON file")
    name: str | None = Field(default=None, description="Table name (default: file stem)")
    original_filename: str | None = Field(default=None, description="Display name for uploads")


class LocalDatasetIngestor:
    name = "local_dataset"
    description = "Register a CSV, Parquet, or JSON file as a queryable, profiled dataset."
    InputSchema = LocalDatasetInput

    async def ingest(self, ctx: PluginContext, params: LocalDatasetInput) -> IngestResult:
        path = Path(params.path)
        display = params.original_filename or path.name
        fmt = FORMATS.get(Path(display).suffix.lower())
        if fmt is None:
            raise ValueError(f"unsupported file type: {Path(display).suffix or 'none'}")
        if not await asyncio.to_thread(path.is_file):
            raise ValueError("file not found")
        blob_hash = await asyncio.to_thread(ctx.blobs.put_file, path)
        if existing := await ctx.store.get_dataset_by_blob(blob_hash):
            await ctx.store.link_project_source(ctx.project_id, existing.id)
            return IngestResult(skipped_duplicates=1, datasets=[existing])
        base = sanitize_table_name(params.name or Path(display).stem)
        name, n = base, 2
        while await ctx.store.get_dataset_by_name(name) is not None:
            name, n = f"{base[:58]}_{n}", n + 1
        source = ctx.blobs.path_for(blob_hash)
        row_count, columns = await ctx.analytics.register_file(source, name, fmt)
        dataset = Dataset(
            id=new_id("ds"),
            name=name,
            source_plugin=self.name,
            source_uri=display,
            blob_hash=blob_hash,
            row_count=row_count,
            columns=columns,
            ingested_at=utcnow(),
            metadata={"format": fmt},
        )
        await ctx.store.add_dataset(dataset, project_id=ctx.project_id)
        return IngestResult(datasets=[dataset])


PLUGINS = [LocalDatasetIngestor()]
