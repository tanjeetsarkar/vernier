"""Canonical Pydantic models for the resilient Medallion data pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class PipelineStage(StrEnum):
    QUEUED = "queued"
    ACQUIRING = "acquiring"
    VALIDATING = "validating"
    INDEXING = "indexing"
    READY = "ready"
    DEGRADED = "degraded"  # Partial success; some rows sent to DLQ
    FAILED = "failed"


class SyncSchedule(BaseModel):
    schedule_id: str
    project_id: str
    source_id: str
    ingestor_name: str  # e.g. "dlt_connector", "rss_news", "web_url"
    cron_expr: str  # Standard 5-field cron, e.g. "0 */6 * * *"
    config_encrypted: str  # Fernet-encrypted JSON connector params (plaintext JSON until M5)
    cursor_state_json: str = "{}"  # Incremental watermark persisted across runs
    enabled: bool = True
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None


class QualityCheckResult(BaseModel):
    check_name: str
    passed: bool
    severity: str  # "error" | "warning"
    affected_rows: int = 0
    details: str = ""


class PipelineRun(BaseModel):
    run_id: str
    project_id: str
    source_id: str
    idempotency_key: str  # f"{source_id}:{content_hash}:{schema_version}"
    stage: PipelineStage = PipelineStage.QUEUED
    bronze_hash: str | None = None
    silver_snapshot_path: str | None = None
    rows_ingested: int = 0
    rows_quarantined: int = 0
    quality_checks: list[QualityCheckResult] = Field(default_factory=list)
    error_message: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class DlqRecord(BaseModel):
    dlq_id: str
    pipeline_run_id: str
    source_id: str
    row_index: int | None = None
    raw_payload_json: str
    error_code: str  # e.g. "SCHEMA_DRIFT", "TYPE_COERCION", "HTTP_429"
    error_detail: str
    replayed: bool = False
    created_at: datetime


class QualityReport(BaseModel):
    valid_rows: int
    quarantined_rows: int
    checks: list[QualityCheckResult] = Field(default_factory=list)
    normalized_columns: dict[str, str] = Field(default_factory=dict)
    dlq_records: list[DlqRecord] = Field(default_factory=list)
    has_errors: bool = False
