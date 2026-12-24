"""Recurring Watch models matching Alembic revision `0002_v1_0_pipeline_and_watches`."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from croniter import croniter
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Watch(BaseModel):
    watch_id: str
    project_id: str
    name: str
    semantic_entry_id: str | None = None
    decision_id: str | None = None
    source_id: str | None = None
    cron_expr: str
    enabled: bool = True
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    last_status: str | None = None
    last_result: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class WatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    semantic_entry_id: str = Field(min_length=1, max_length=80)
    decision_id: str | None = Field(default=None, max_length=80)
    source_id: str | None = Field(default=None, max_length=80)
    cron_expr: str = Field(min_length=5, max_length=120)
    enabled: bool = True

    @field_validator("cron_expr")
    @classmethod
    def valid_cron(cls, value: str) -> str:
        expr = value.strip()
        if not croniter.is_valid(expr):
            raise ValueError(f"invalid cron expression: {value!r}")
        return expr


class WatchPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    cron_expr: str | None = Field(default=None, min_length=5, max_length=120)
    enabled: bool | None = None
    decision_id: str | None = Field(default=None, max_length=80)
    source_id: str | None = Field(default=None, max_length=80)

    @field_validator("cron_expr")
    @classmethod
    def valid_cron(cls, value: str | None) -> str | None:
        if value is None:
            return None
        expr = value.strip()
        if not croniter.is_valid(expr):
            raise ValueError(f"invalid cron expression: {value!r}")
        return expr


class WatchRunEnqueueResponse(BaseModel):
    watch_id: str
    job_id: str
    status: str = "queued"
