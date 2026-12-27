"""Dead-Letter Queue (DLQ) persistence and safe Silver snapshot replay."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pyarrow.parquet as pq
from pydantic import BaseModel, Field

from omni_bi.models import new_id
from omni_bi.pipeline.models import DlqRecord, QualityCheckResult
from omni_bi.pipeline.quality import (
    MAX_DLQ_ROWS_PER_RUN,
    expected_schema_from_profiles,
    validate_dataframe,
)

if TYPE_CHECKING:
    from omni_bi.store.base import MetadataStore


class DlqReplayResult(BaseModel):
    dlq_id: str
    replayed: bool
    dataset_id: str | None = None
    silver_snapshot_path: str | None = None
    reason: str | None = None
    checks: list[QualityCheckResult] = Field(default_factory=list)


async def quarantine_rows(
    store: MetadataStore,
    records: list[DlqRecord],
    *,
    limit: int = MAX_DLQ_ROWS_PER_RUN,
) -> int:
    """Persist up to `limit` malformed row records in `dlq_records` via `MetadataStore`."""
    if not records or limit <= 0:
        return 0
    return await store.add_dlq_records(records[:limit])


async def replay_dlq_record(
    store: MetadataStore,
    *,
    silver_dir: Path,
    dlq_id: str,
    project_id: str | None = None,
    blobs: Any | None = None,
    silver_cache_dir: Path | None = None,
) -> DlqReplayResult:
    """Re-validate a quarantined record and, if valid, append it to a new immutable Silver snapshot."""
    from omni_bi.pipeline.medallion import (
        profile_parquet,
        silver_snapshot_path,
        write_silver_parquet,
    )

    record = await store.get_dlq_record(dlq_id)
    if record is None:
        raise LookupError(f"DLQ record not found: {dlq_id}")
    if record.replayed:
        raise ValueError(f"DLQ record already replayed: {dlq_id}")

    dataset = (
        await store.get_dataset(record.source_id, project_id=project_id)
        if project_id is not None
        else None
    )
    if dataset is None and project_id is not None:
        candidates = await store.list_datasets(project_id=project_id)
        dataset = next((d for d in candidates if d.id == record.source_id or d.name == record.source_id), None)
    if dataset is None:
        dataset = await store.get_dataset_by_name(record.source_id)
    if dataset is None or not dataset.active_snapshot_path:
        raise ValueError(f"target dataset or active Silver snapshot not found for {record.source_id}")

    active_path = dataset.active_snapshot_path

    def _resolve_active() -> Path | None:
        from omni_bi.store.s3_blob_store import S3BlobStore, is_s3_uri, parse_s3_uri

        if is_s3_uri(active_path):
            if not isinstance(blobs, S3BlobStore):
                return None
            bucket, key = parse_s3_uri(active_path)
            cache_root = (silver_cache_dir or blobs.cache_dir / "silver_cache").resolve()
            local_target = (cache_root / key).resolve()
            if not local_target.is_relative_to(cache_root):
                return None
            return blobs.get_object_to_path(key, local_target, bucket=bucket)
        resolved = Path(active_path).resolve()
        if not resolved.is_relative_to(silver_dir.resolve()) or not resolved.is_file():
            return None
        return resolved

    current_path = await asyncio.to_thread(_resolve_active)
    if current_path is None:
        raise ValueError(f"active Silver snapshot missing for dataset {dataset.id}")

    try:
        payload = json.loads(record.raw_payload_json)
    except json.JSONDecodeError as exc:
        return DlqReplayResult(
            dlq_id=dlq_id,
            replayed=False,
            dataset_id=dataset.id,
            reason=f"invalid JSON payload: {exc}",
        )
    if not isinstance(payload, dict):
        return DlqReplayResult(
            dlq_id=dlq_id,
            replayed=False,
            dataset_id=dataset.id,
            reason="DLQ payload must be a JSON object",
        )

    expected_schema = expected_schema_from_profiles(dataset.columns)
    candidate_df = pd.DataFrame([payload])
    clean_row_df, report = await asyncio.to_thread(
        validate_dataframe,
        candidate_df,
        pipeline_run_id=record.pipeline_run_id,
        source_id=record.source_id,
        expected_schema=expected_schema,
    )
    if len(clean_row_df) != 1 or report.quarantined_rows > 0:
        detail = "; ".join(
            d.error_detail for d in report.dlq_records
        ) or "; ".join(c.details for c in report.checks if not c.passed)
        return DlqReplayResult(
            dlq_id=dlq_id,
            replayed=False,
            dataset_id=dataset.id,
            reason=detail or "row failed validation on replay",
            checks=report.checks,
        )

    def _merge() -> pd.DataFrame:
        existing_df = pq.read_table(current_path).to_pandas()
        aligned = clean_row_df.reindex(columns=existing_df.columns)
        for col in existing_df.columns:
            if col in aligned.columns and not bool(aligned[col].isna().all()):
                with contextlib.suppress(TypeError, ValueError):
                    aligned[col] = aligned[col].astype(existing_df[col].dtype)
        return pd.concat([existing_df, aligned], ignore_index=True)

    merged_df = await asyncio.to_thread(_merge)
    from omni_bi.store.s3_blob_store import S3BlobStore, silver_object_key

    snap_id = new_id("snp")
    new_snapshot = silver_snapshot_path(silver_dir, dataset.id, snap_id)
    await asyncio.to_thread(write_silver_parquet, merged_df, new_snapshot)
    row_count, columns = await asyncio.to_thread(profile_parquet, new_snapshot)
    if isinstance(blobs, S3BlobStore):
        snapshot_uri = await asyncio.to_thread(
            blobs.put_object_file,
            silver_object_key(dataset.id, snap_id),
            new_snapshot,
            content_type="application/vnd.apache.parquet",
        )
    else:
        snapshot_uri = str(new_snapshot)
    await store.update_dataset_snapshot(
        dataset.id,
        active_snapshot_path=snapshot_uri,
        blob_hash=dataset.blob_hash,
        row_count=row_count,
        columns=columns,
        metadata={"last_replayed_dlq_id": dlq_id},
    )
    await store.mark_dlq_replayed(dlq_id)
    return DlqReplayResult(
        dlq_id=dlq_id,
        replayed=True,
        dataset_id=dataset.id,
        silver_snapshot_path=snapshot_uri,
        checks=report.checks,
    )
