"""Shared contracts for Phase 5 bulk batch orchestration and Reflector learning events."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vernier_contracts.jobs import BatchJob, BatchJobStatus, BatchJobType, SubJob

LearningTrigger = Literal["run_completed", "approval_rejected", "decision_outcome"]
TERMINAL_BATCH_STATUSES: frozenset[BatchJobStatus] = frozenset(
    {"completed", "partial_failed", "failed", "cancelled"}
)


def compute_batch_rollup(
    current_status: str,
    total_items: int,
    counts: Mapping[str, int],
) -> tuple[BatchJobStatus, int, int]:
    """Compute `(next_status, completed_items, failed_items)` atomically without regressing terminals."""
    completed = int(counts.get("completed", 0))
    failed = int(counts.get("failed", 0)) + int(counts.get("dlq", 0))
    running = int(counts.get("running", 0))
    in_progress = int(counts.get("queued", 0)) + running

    if current_status == "cancelled":
        status: BatchJobStatus = "cancelled"
    elif current_status in TERMINAL_BATCH_STATUSES:
        status = current_status  # type: ignore[assignment]
    elif in_progress > 0:
        status = "running" if (running > 0 or completed > 0 or failed > 0) else "queued"
    elif total_items == 0 or completed == total_items:
        status = "completed"
    elif completed > 0 and failed > 0:
        status = "partial_failed"
    else:
        status = "failed"
    return status, completed, failed


class BatchCreateRequest(BaseModel):
    """Body accepted by `POST /v1/batches`."""

    model_config = ConfigDict(extra="forbid")

    job_type: BatchJobType
    items: list[dict[str, Any]] = Field(min_length=1, max_length=500)
    max_in_flight: int = Field(default=5, ge=1, le=50)
    max_retries: int = Field(default=3, ge=0, le=5)
    idempotency_key: str = Field(min_length=1, max_length=128)


class BatchSubJobMessage(BaseModel):
    """Stream message published to `vernier:jobs:harness:batch` or `vernier:jobs:worker`."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(min_length=1)
    item_id: str = Field(min_length=1)
    item_index: int = Field(ge=0)
    project_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    job_type: BatchJobType
    payload_json: dict[str, Any] = Field(default_factory=dict)
    principal_token: str = Field(default="")
    max_retries: int = Field(default=3, ge=0, le=10)


class BatchJobCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queued: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    dlq: int = 0


class BatchJobDetail(BaseModel):
    """Detailed view returned by `GET /v1/batches/{batch_id}`."""

    model_config = ConfigDict(extra="forbid")

    batch: BatchJob
    counts: BatchJobCounts
    items: list[SubJob] = Field(default_factory=list)


class LearningCompletedEvent(BaseModel):
    """Message published on `vernier:learning:completed` for Hermes-style Reflector."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    trigger: LearningTrigger = "run_completed"
    source_id: str | None = None
    feedback_note: str | None = None
