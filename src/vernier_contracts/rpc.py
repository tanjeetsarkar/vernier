"""Wire contracts for Core's `/internal/v1/*` RPC gateway (all 8 endpoints)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class InternalToolRequest(BaseModel):
    """Execute a Core-owned non-action tool. Authority claims always come from the JWT."""

    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(min_length=1, max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)
    run_id: str | None = None
    observed_ids: list[str] = Field(default_factory=list)
    observed_urls: list[str] = Field(default_factory=list)
    private_terms: list[str] = Field(default_factory=list)


class InternalActionRequest(BaseModel):
    """Execute an HITL-approved Action plugin with strict SHA-256 `args_digest` verification."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(min_length=1)
    action_name: str = Field(min_length=1, max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)
    args_digest: str = Field(min_length=64, max_length=64)
    run_id: str = Field(min_length=1)


class InternalToolResponse(BaseModel):
    """Normalized result returned by `/internal/v1/tools/execute` and `/actions/execute`."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    data: Any = None
    citations: list[str] = Field(default_factory=list)
    leads: list[str] = Field(default_factory=list)
    summary: str = ""
    details: list[dict[str, str]] = Field(default_factory=list)
    view_spec: dict[str, Any] | None = None
    decision: dict[str, Any] | None = None
    skipped: bool = False
    error: str | None = None
    sql_failure: str | None = None


class RunCommitRequest(BaseModel):
    """Atomically validate and persist final run outputs, report patch, and ontology triples."""

    model_config = ConfigDict(extra="forbid")

    final_answer: str = Field(min_length=1)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    observed_ids: list[str] = Field(default_factory=list)
    unverified_ids: list[str] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)
    views: list[dict[str, Any]] = Field(default_factory=list)
    sql_results: list[dict[str, Any]] = Field(default_factory=list)
    doc_snippets: list[dict[str, Any]] = Field(default_factory=list)
    ontology_triples: list[dict[str, Any]] = Field(default_factory=list)
    update_living_report: bool = True
    report_reconciliation: dict[str, Any] | None = None
    rich_viz_specs: list[dict[str, Any]] = Field(default_factory=list)
    trigger_reason: Literal["user_run", "watch", "batch", "manual_edit"] = "user_run"


class RunCommitResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: Literal["completed"] = "completed"
    final_answer: str
    view_spec_ids: list[str] = Field(default_factory=list)
    unverified_ids: list[str] = Field(default_factory=list)
    report_version: int | None = None
    blueprint_version: int | None = None
    diff_id: str | None = None
    ontology_nodes_added: int = 0
    ontology_edges_added: int = 0


class ProjectIntelSnapshot(BaseModel):
    """Tier-1 project intelligence snapshot scoped strictly to the JWT's `project_id`."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    project_name: str = ""
    deployment_mode: str = "self_hosted"
    report_outline: dict[str, Any] | None = None
    covered_facets: list[str] = Field(default_factory=list)
    top_nodes: list[dict[str, Any]] = Field(default_factory=list)
    top_edges: list[dict[str, Any]] = Field(default_factory=list)
    datasets: list[dict[str, Any]] = Field(default_factory=list)
    documents: list[dict[str, Any]] = Field(default_factory=list)
    semantic_metrics_md: str = ""
    blueprint: dict[str, Any] | None = None
    active_pack: dict[str, Any] | None = None
    web_search_enabled: bool = False
    has_project_intelligence: bool = False
    tier1_text: str = ""


class InternalLlmToolCall(BaseModel):
    """Serialized tool invocation returned by Core's zero-trust LLM gateway."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    arguments: str = "{}"


class InternalLlmChatRequest(BaseModel):
    """Completion request proxied through Core so API keys never enter Harness."""

    model_config = ConfigDict(extra="forbid")

    messages: list[dict[str, Any]] = Field(default_factory=list)
    tools: list[dict[str, Any]] = Field(default_factory=list)
    model_id: str | None = Field(default=None, max_length=200)
    tier: Literal["primary", "fast"] = "primary"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    timeout_seconds: float | None = Field(default=None, gt=0.0, le=600.0)


class InternalLlmChatResponse(BaseModel):
    """Completion result with exact server-computed pricing and cache metrics."""

    model_config = ConfigDict(extra="forbid")

    content: str | None = None
    tool_calls: list[InternalLlmToolCall] = Field(default_factory=list)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    resolved_model_id: str = ""
    provider_id: str = ""


class InternalToolSpec(BaseModel):
    """Schema metadata for one Core-owned tool or action exposed to `vernier-harness`."""

    model_config = ConfigDict(extra="forbid")

    name: str
    category: Literal["tool", "action"]
    description: str
    parameters: dict[str, Any]
    requires_approval: bool = False
    uses_web: bool = False
    available: bool = True


class InternalToolsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools: list[InternalToolSpec] = Field(default_factory=list)


class TokenRefreshResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    expires_at: int
    project_id: str
    role: str
    run_id: str | None = None


class TokenReissueRequest(BaseModel):
    """Request a fresh JWT for an active run whose delegated token expired in a queue/crash."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    expired_token: str = Field(min_length=1)


class InternalApprovalCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1)
    action_plugin: str = Field(min_length=1, max_length=100)
    action_args: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(min_length=1, max_length=1_000)
    tool_call_id: str | None = None


class InternalApprovalResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: str
    run_id: str
    action_plugin: str
    args_digest: str
    tool_call_id: str | None = None
    status: Literal["pending", "approved", "rejected"]
    execution_status: Literal["not_started", "running", "succeeded", "failed", "uncertain"]
    note: str | None = None
    decided_at: datetime | None = None
    created_at: datetime


class InternalAuditRequest(BaseModel):
    """Audit event submitted by Harness; actor and project are ALWAYS derived from the JWT."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, max_length=80)
    target_type: str = Field(default="", max_length=80)
    target_id: str | None = None
    outcome: Literal["ok", "denied", "error"] = "ok"
    details: dict[str, Any] = Field(default_factory=dict)
