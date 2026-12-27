"""Medallion Bronze -> Silver immutable Parquet writer and DuckDB snapshot profiler."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import BaseModel

from omni_bi.models import ColumnProfile, SemanticEntry, new_id, utcnow
from omni_bi.pipeline.dlq import quarantine_rows
from omni_bi.pipeline.models import PipelineRun, PipelineStage, QualityReport
from omni_bi.pipeline.quality import (
    MAX_DLQ_ROWS_PER_RUN,
    expected_schema_from_profiles,
    load_raw_dataframe,
    null_rates_from_profiles,
    validate_dataframe,
)

if TYPE_CHECKING:
    from omni_bi.store.base import BlobStore, MetadataStore


class PromotionResult(BaseModel):
    """Output of promoting one raw source artifact through Bronze -> Quality -> Silver."""

    pipeline_run: PipelineRun
    bronze_hash: str
    silver_snapshot_path: Path | None = None
    silver_snapshot_uri: str | None = None
    row_count: int = 0
    columns: list[ColumnProfile] = []
    quality_report: QualityReport
    duplicate_bronze: bool = False


def silver_snapshot_path(silver_dir: Path, dataset_id: str, snapshot_id: str) -> Path:
    """Canonical immutable Silver snapshot path: `<silver_dir>/<dataset_id>/<snapshot_id>.parquet`."""
    return silver_dir.resolve() / dataset_id / f"{snapshot_id}.parquet"


def write_silver_parquet(df: pd.DataFrame, target: Path) -> Path:
    """Atomically write an immutable Silver Parquet snapshot (temp file -> fsync -> os.replace)."""
    resolved = target.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if resolved.exists():
        raise FileExistsError(f"silver snapshot already exists and is immutable: {resolved}")
    table = pa.Table.from_pandas(df, preserve_index=False)
    fd, tmp_name = tempfile.mkstemp(dir=resolved.parent, suffix=".parquet.tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        pq.write_table(table, tmp_path)
        with tmp_path.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_path, resolved)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return resolved


def profile_parquet(
    parquet_path: Path, *, memory_limit: str = "1GB", threads: int = 2
) -> tuple[int, list[ColumnProfile]]:
    """Profile a Silver Parquet snapshot using an isolated `:memory:` DuckDB connection."""
    from omni_bi.store.duckdb_store import profile_duckdb_relation

    resolved = parquet_path.resolve()
    escaped = str(resolved).replace("'", "''")
    con = duckdb.connect(
        ":memory:", config={"memory_limit": memory_limit, "threads": threads}
    )
    try:
        con.execute("SET allowed_paths = ?", [[str(resolved)]])
        con.execute("SET enable_external_access = false")
        con.execute("SET autoinstall_known_extensions = false")
        con.execute("SET autoload_known_extensions = false")
        con.execute("SET lock_configuration = true")
        return profile_duckdb_relation(con, f"read_parquet('{escaped}')")
    finally:
        con.close()


async def promote_to_silver(
    *,
    source_path: Path | None = None,
    raw_bytes: bytes | None = None,
    fmt: str,
    dataset_id: str,
    source_id: str,
    project_id: str,
    blobs: BlobStore,
    silver_dir: Path,
    store: MetadataStore | None = None,
    pipeline_run_id: str | None = None,
    idempotency_key: str | None = None,
    schema_version: str = "v1",
    expected_schema: dict[str, str] | None = None,
    prior_columns: list[ColumnProfile] | None = None,
    semantic_entries: list[SemanticEntry] | None = None,
    max_dlq_rows: int = MAX_DLQ_ROWS_PER_RUN,
    snapshot_id: str | None = None,
) -> PromotionResult:
    """Land raw input in Bronze, validate via quality gate + DLQ, and write immutable Silver Parquet."""
    if (source_path is None) == (raw_bytes is None):
        raise ValueError("provide exactly one of source_path or raw_bytes")

    # 1. Immutable Bronze landing FIRST (before any parsing or validation).
    if source_path is not None:
        bronze_hash = await asyncio.to_thread(blobs.put_file, source_path)
    else:
        assert raw_bytes is not None
        bronze_hash = await asyncio.to_thread(blobs.put_bytes, raw_bytes)
    bronze_path = blobs.path_for(bronze_hash)

    run_id = pipeline_run_id or new_id("prn")
    key = idempotency_key or f"{source_id}:{bronze_hash}:{schema_version}"
    now = utcnow()
    run = PipelineRun(
        run_id=run_id,
        project_id=project_id,
        source_id=source_id,
        idempotency_key=key,
        stage=PipelineStage.VALIDATING,
        bronze_hash=bronze_hash,
        started_at=now,
    )
    if store is not None:
        existing = await store.get_pipeline_run(run_id) if pipeline_run_id else None
        if existing is None:
            run = await store.create_pipeline_run(run)
            run_id = run.run_id
        run = await store.update_pipeline_run(
            run_id, stage=PipelineStage.VALIDATING, bronze_hash=bronze_hash
        )

    # 2. Load raw DataFrame & validate against expected/prior schema + semantic entries.
    inferred_schema = (
        expected_schema
        if expected_schema is not None
        else (expected_schema_from_profiles(prior_columns) if prior_columns else None)
    )
    prior_nulls = null_rates_from_profiles(prior_columns) if prior_columns else None
    raw_df = await asyncio.to_thread(
        load_raw_dataframe, bronze_path, fmt, preserve_strings=inferred_schema is not None
    )
    clean_df, report = await asyncio.to_thread(
        validate_dataframe,
        raw_df,
        pipeline_run_id=run_id,
        source_id=source_id,
        expected_schema=inferred_schema,
        prior_null_rates=prior_nulls,
        prior_schema=(
            expected_schema_from_profiles(prior_columns) if prior_columns else None
        ),
        semantic_entries=semantic_entries,
        max_dlq_rows=max_dlq_rows,
    )

    # 3. Persist quarantined rows (up to max_dlq_rows).
    if store is not None and report.dlq_records:
        await quarantine_rows(store, report.dlq_records, limit=max_dlq_rows)

    # 4. Empty or 100%-quarantined batch -> FAILED; never overwrite active Silver snapshot.
    if len(clean_df) == 0:
        err_summary = "; ".join(
            c.details or c.check_name for c in report.checks if not c.passed
        ) or "dataset contains no valid rows"
        completed = utcnow()
        if store is not None:
            run = await store.update_pipeline_run(
                run_id,
                stage=PipelineStage.FAILED,
                rows_ingested=0,
                rows_quarantined=report.quarantined_rows,
                quality_checks=report.checks,
                error_message=err_summary,
                completed_at=completed,
            )
        else:
            run = run.model_copy(
                update={
                    "stage": PipelineStage.FAILED,
                    "rows_ingested": 0,
                    "rows_quarantined": report.quarantined_rows,
                    "quality_checks": report.checks,
                    "error_message": err_summary,
                    "completed_at": completed,
                }
            )
        return PromotionResult(
            pipeline_run=run,
            bronze_hash=bronze_hash,
            silver_snapshot_path=None,
            row_count=0,
            columns=[],
            quality_report=report,
        )

    # 5. Atomic immutable Silver Parquet write & isolated DuckDB profiling.
    from omni_bi.store.s3_blob_store import S3BlobStore, silver_object_key

    snap_id = snapshot_id or new_id("snp")
    target = silver_snapshot_path(silver_dir, dataset_id, snap_id)
    await asyncio.to_thread(write_silver_parquet, clean_df, target)
    row_count, columns = await asyncio.to_thread(profile_parquet, target)
    if isinstance(blobs, S3BlobStore):
        obj_key = silver_object_key(dataset_id, snap_id)
        snapshot_uri = await asyncio.to_thread(
            blobs.put_object_file,
            obj_key,
            target,
            content_type="application/vnd.apache.parquet",
        )
    else:
        snapshot_uri = str(target)

    stage = (
        PipelineStage.DEGRADED if report.quarantined_rows > 0 else PipelineStage.READY
    )
    completed = utcnow()
    if store is not None:
        run = await store.update_pipeline_run(
            run_id,
            stage=stage,
            silver_snapshot_path=snapshot_uri,
            rows_ingested=row_count,
            rows_quarantined=report.quarantined_rows,
            quality_checks=report.checks,
            error_message=None,
            completed_at=completed,
        )
    else:
        run = run.model_copy(
            update={
                "stage": stage,
                "silver_snapshot_path": snapshot_uri,
                "rows_ingested": row_count,
                "rows_quarantined": report.quarantined_rows,
                "quality_checks": report.checks,
                "completed_at": completed,
            }
        )

    return PromotionResult(
        pipeline_run=run,
        bronze_hash=bronze_hash,
        silver_snapshot_path=target,
        silver_snapshot_uri=snapshot_uri,
        row_count=row_count,
        columns=columns,
        quality_report=report,
    )


def summarize_cursor_state(raw_json: str | None) -> dict[str, Any]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}
