"""Run dispatch, checkpoint state, and bulk batch job schemas matching migration `0010`."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RunLoopState = Literal[
    "INIT",
    "ROUTE",
    "CONTEXT",
    "THINK",
    "GATE",
    "ACT",
    "VERIFY",
    "COMMIT",
    "PAUSED_HITL",
    "FAILED",
    "CANCELLED",
]

BatchJobType = Literal["bulk_ingest", "bulk_research", "bulk_transform"]
BatchJobStatus = Literal[
    "queued", "running", "completed", "partial_failed", "failed", "cancelled"
]
SubJobStatus = Literal["queued", "running", "completed", "failed", "dlq"]


class RunBudget(BaseModel):
    """Execution limits enforced by the Harness loop on every iteration."""

    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=12, ge=1, le=100)
    max_tool_calls: int = Field(default=24, ge=1, le=1000)
    max_tokens: int = Field(default=500_000, ge=100)
    default_timeout_seconds: int = Field(default=180, ge=5, le=3600)


class RunJob(BaseModel):
    """Dispatch message published from Core to Redis Stream `vernier:jobs:harness:run`."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=8_000)
    principal_token: str = Field(min_length=1)
    model_id: str | None = None
    monthly_remaining_tokens: int | None = None
    bundle_pins: dict[str, str] = Field(default_factory=dict)
    resume_approval_id: str | None = None
    batch_id: str | None = None
    budget: RunBudget = Field(default_factory=RunBudget)
    idempotency_key: str = Field(min_length=1)


class CheckpointState(BaseModel):
    """Row schema mirroring `run_checkpoints` in Alembic migration `0010`."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    step_index: int = Field(ge=0)
    state: RunLoopState
    bundle_pins_json: dict[str, str] = Field(default_factory=dict)
    frozen_memory_json: dict[str, str] = Field(default_factory=dict)
    messages_json: list[dict[str, Any]] = Field(default_factory=list)
    observed_ids_json: list[str] = Field(default_factory=list)
    observed_urls_json: list[str] = Field(default_factory=list)
    steps_used: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)
    active_ms: int = Field(default=0, ge=0)
    created_at: datetime


class BatchJob(BaseModel):
    """Parent batch orchestration record mirroring `batch_jobs`."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(min_length=1)
    project_id: str = Field(min_length=1)
    created_by: str = Field(min_length=1)
    job_type: BatchJobType
    status: BatchJobStatus = "queued"
    total_items: int = Field(ge=0)
    completed_items: int = Field(default=0, ge=0)
    failed_items: int = Field(default=0, ge=0)
    max_in_flight: int = Field(default=5, ge=1, le=100)
    idempotency_key: str = Field(min_length=1)
    created_at: datetime
    updated_at: datetime


class SubJob(BaseModel):
    """Child item record mirroring `batch_job_items`."""

    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(min_length=1)
    batch_id: str = Field(min_length=1)
    item_index: int = Field(ge=0)
    payload_json: dict[str, Any] = Field(default_factory=dict)
    status: SubJobStatus = "queued"
    attempts: int = Field(default=0, ge=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    run_id: str | None = None
    result_json: dict[str, Any] | None = None
    error: str | None = None
    updated_at: datetime
