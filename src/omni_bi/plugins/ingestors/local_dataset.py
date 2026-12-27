"""`local_dataset`: promote a CSV/Parquet/JSON file through Medallion Bronze -> Silver Parquet."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import Dataset, new_id, utcnow
from omni_bi.pipeline.medallion import promote_to_silver
from omni_bi.pipeline.models import PipelineStage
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

        # Immutable Bronze landing FIRST so duplicates short-circuit without re-parsing.
        blob_hash = await asyncio.to_thread(ctx.blobs.put_file, path)
        if existing := await ctx.store.get_dataset_by_blob(blob_hash):
            await ctx.store.link_project_source(ctx.project_id, existing.id)
            return IngestResult(skipped_duplicates=1, datasets=[existing])

        base = sanitize_table_name(params.name or Path(display).stem)
        name, n = base, 2
        while await ctx.store.get_dataset_by_name(name) is not None:
            name, n = f"{base[:58]}_{n}", n + 1

        ds_id = new_id("ds")
        semantic_entries = await ctx.store.list_semantic_entries(
            dataset_name=name,
            project_id=ctx.project_id,
            include_global=ctx.include_global_knowledge,
        )
        promoted = await promote_to_silver(
            source_path=path,
            fmt=fmt,
            dataset_id=ds_id,
            source_id=ds_id,
            project_id=ctx.project_id,
            blobs=ctx.blobs,
            silver_dir=ctx.settings.silver_dir,
            store=ctx.store,
            semantic_entries=semantic_entries,
        )
        if promoted.pipeline_run.stage == PipelineStage.FAILED or promoted.silver_snapshot_path is None:
            raise ValueError(
                promoted.pipeline_run.error_message or "dataset failed quality validation"
            )

        warnings: list[str] = []
        if promoted.pipeline_run.stage == PipelineStage.DEGRADED:
            warnings.append(
                f"pipeline run {promoted.pipeline_run.run_id} degraded: "
                f"{promoted.pipeline_run.rows_quarantined} row(s) quarantined to DLQ"
            )
        if promoted.quality_report.normalized_columns:
            renamed = {
                k: v for k, v in promoted.quality_report.normalized_columns.items() if k != v
            }
            if renamed:
                warnings.append(
                    f"normalized columns to snake_case: {', '.join(f'{k}->{v}' for k, v in renamed.items())}"
                )

        dataset = Dataset(
            id=ds_id,
            name=name,
            source_plugin=self.name,
            source_uri=display,
            blob_hash=promoted.bronze_hash,
            row_count=promoted.row_count,
            columns=promoted.columns,
            ingested_at=utcnow(),
            active_snapshot_path=(
                promoted.pipeline_run.silver_snapshot_path or str(promoted.silver_snapshot_path)
            ),
            metadata={
                "format": fmt,
                "pipeline_run_id": promoted.pipeline_run.run_id,
                "pipeline_stage": str(promoted.pipeline_run.stage),
            },
        )
        await ctx.store.add_dataset(dataset, project_id=ctx.project_id)
        return IngestResult(datasets=[dataset], warnings=warnings)


PLUGINS = [LocalDatasetIngestor()]
