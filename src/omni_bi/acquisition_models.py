"""Public provenance and manual-resolution state for blocked acquisition attempts."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

BlockReason = Literal["robots_denied", "auth_required", "challenge", "paywall", "rate_limited"]


class FreeMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    author: str | None = None
    published_at: str | None = None


class BlockedSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    original_url: str
    url: str
    ui_state: Literal["paywall", "blocked", "normal"]
    reason: BlockReason
    status_code: int
    metadata: FreeMetadata
    snapshot_sha256: str
    attempted_at: datetime
    resolved_document_id: str | None = None
    clip_sha256: str | None = None
    primary_source_pivots: tuple[str, ...] = ("SEC EDGAR", "CourtListener", "OpenAlex")
