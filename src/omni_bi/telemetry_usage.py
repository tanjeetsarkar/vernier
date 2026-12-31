"""Pillar 3 telemetry: per-user/project token usage, cost estimates, latency, and budget gates."""

from __future__ import annotations

import contextlib
import contextvars
import logging
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from omni_bi.config import Settings
    from vernier_contracts.settings_v2 import RuntimeLimitsConfig

log = logging.getLogger(__name__)

UsageKind = Literal["llm", "sql", "run", "dlq"]

# USD per 1M tokens (prompt, completion). Local/Ollama/mock/unknown models default to (0.0, 0.0).
DEFAULT_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "claude-3.5-sonnet": (3.00, 15.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "gemini-2.5-flash": (0.15, 0.60),
}


class UsageEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    timestamp: datetime
    month: str
    project_id: str | None = None
    user_id: str = "local"
    run_id: str | None = None
    event_kind: UsageKind = "llm"
    model: str | None = None
    tier: Literal["primary", "fast"] | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    latency_ms: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class BudgetStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    month: str
    tokens_used: int = 0
    monthly_token_budget: int = 0
    percent_used: float = 0.0
    warn_at_percent: int = 80
    warn: bool = False
    exceeded: bool = False


class UserBudgetStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    month: str
    tokens_used: int = 0
    monthly_token_limit: int = 0
    token_percent_used: float = 0.0
    usd_used: float = 0.0
    monthly_usd_limit: float = 0.0
    usd_percent_used: float = 0.0
    warn_at_percent: int = 80
    warn: bool = False
    exceeded: bool = False
    exceeded_reason: Literal["tokens", "usd"] | None = None


class UsageBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    event_count: int = 0


class ProjectUsageBucket(UsageBucket):
    monthly_token_budget: int = 0
    percent_used: float = 0.0
    warn: bool = False
    exceeded: bool = False


class UsageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    total_estimated_cost_usd: float = 0.0
    avg_run_latency_ms: float = 0.0
    dlq_rate: float = 0.0
    by_project: list[ProjectUsageBucket] = Field(default_factory=list)
    by_user: list[UsageBucket] = Field(default_factory=list)
    by_model: list[UsageBucket] = Field(default_factory=list)
    models: dict[str, str] = Field(default_factory=dict)
    default_project_monthly_tokens: int = 0


class ProjectBudgetExceededError(RuntimeError):
    """Raised when a project reaches its configured monthly token cap."""

    def __init__(self, status: BudgetStatus) -> None:
        self.status = status
        super().__init__(
            f"Project {status.project_id} exceeded its monthly token budget "
            f"({status.tokens_used:,} / {status.monthly_token_budget:,} tokens for {status.month})"
        )


class UserBudgetExceededError(RuntimeError):
    """Raised when a user reaches their configured monthly token or USD quota."""

    def __init__(self, status: UserBudgetStatus) -> None:
        self.status = status
        if status.exceeded_reason == "usd":
            detail = (
                f"User {status.user_id} exceeded monthly USD budget "
                f"(${status.usd_used:.2f} / ${status.monthly_usd_limit:.2f} for {status.month})"
            )
        else:
            detail = (
                f"User {status.user_id} exceeded monthly token budget "
                f"({status.tokens_used:,} / {status.monthly_token_limit:,} tokens for {status.month})"
            )
        super().__init__(detail)


class UsageStore(Protocol):
    async def append_usage_event(self, event: UsageEvent) -> None: ...

    async def get_project_monthly_budget(self, project_id: str) -> int | None: ...

    async def sum_project_tokens_for_month(self, project_id: str, month: str) -> int: ...

    async def get_local_user_by_id(self, user_id: str) -> dict[str, Any] | None: ...

    async def sum_user_usage_for_month(self, user_id: str, month: str) -> tuple[int, float]: ...


@dataclass(frozen=True)
class UsageContext:
    store: UsageStore
    project_id: str
    user_id: str = "local"
    run_id: str | None = None


_ACTIVE_USAGE_CTX: contextvars.ContextVar[UsageContext | None] = contextvars.ContextVar(
    "omni_active_usage_ctx", default=None
)


@contextlib.contextmanager
def usage_scope(
    store: UsageStore | None,
    *,
    project_id: str,
    user_id: str = "local",
    run_id: str | None = None,
) -> Iterator[None]:
    """Bind project/user/run context so helper LLM calls attribute `tier='fast'` usage."""
    if store is None:
        yield
        return
    token = _ACTIVE_USAGE_CTX.set(
        UsageContext(store=store, project_id=project_id, user_id=user_id, run_id=run_id)
    )
    try:
        yield
    finally:
        _ACTIVE_USAGE_CTX.reset(token)


def current_usage_context() -> UsageContext | None:
    return _ACTIVE_USAGE_CTX.get()


def current_month_utc(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m")


def estimate_cost_usd(
    model: str | None,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    pricing: Mapping[str, tuple[float, float]] | None = None,
) -> float:
    """Estimate USD cost for a completion call; returns 0.0 for local/mock/unknown models."""
    if not model or (prompt_tokens <= 0 and completion_tokens <= 0):
        return 0.0
    lowered = model.strip().lower()
    if lowered.startswith(("ollama/", "mock")) or lowered == "mock":
        return 0.0
    bare = lowered.split("/", 1)[-1]
    table = pricing or DEFAULT_MODEL_PRICING_PER_1M
    rates = table.get(lowered) or table.get(bare)
    if rates is None:
        for prefix, candidate in sorted(table.items(), key=lambda item: -len(item[0])):
            if bare.startswith(prefix):
                rates = candidate
                break
    if rates is None:
        return 0.0
    in_rate, out_rate = rates
    cost = (max(0, prompt_tokens) * in_rate + max(0, completion_tokens) * out_rate) / 1_000_000.0
    return round(cost, 8)


async def record_usage(
    store: UsageStore | None,
    *,
    event_kind: UsageKind = "llm",
    project_id: str | None = None,
    user_id: str = "local",
    run_id: str | None = None,
    model: str | None = None,
    tier: Literal["primary", "fast"] | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    estimated_cost_usd: float | None = None,
    latency_ms: int = 0,
    metadata: Mapping[str, Any] | None = None,
    timestamp: datetime | None = None,
) -> UsageEvent | None:
    """Persist a usage telemetry event. Soft-fails with a warning on unexpected store errors."""
    ts = (timestamp or datetime.now(UTC)).astimezone(UTC)
    p_tok = max(0, int(prompt_tokens))
    c_tok = max(0, int(completion_tokens))
    cost = (
        round(max(0.0, estimated_cost_usd), 8)
        if estimated_cost_usd is not None
        else estimate_cost_usd(model, p_tok, c_tok)
    )
    event = UsageEvent(
        id=f"usg_{uuid.uuid4().hex[:16]}",
        timestamp=ts,
        month=ts.strftime("%Y-%m"),
        project_id=project_id,
        user_id=user_id or "local",
        run_id=run_id,
        event_kind=event_kind,
        model=model,
        tier=tier,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        total_tokens=p_tok + c_tok,
        estimated_cost_usd=cost,
        latency_ms=max(0, int(latency_ms)),
        metadata=dict(metadata or {}),
    )
    if store is None:
        return None
    try:
        await store.append_usage_event(event)
        return event
    except Exception as exc:
        log.warning("Usage telemetry update failed (%s)", type(exc).__name__)
        return None


async def record_scoped_llm_usage(
    *,
    model: str | None,
    tier: Literal["primary", "fast"],
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int = 0,
    metadata: Mapping[str, Any] | None = None,
) -> None:
    """Record token usage if a `usage_scope(...)` is active (used by `tier='fast'` helpers)."""
    ctx = _ACTIVE_USAGE_CTX.get()
    if ctx is None:
        return
    await record_usage(
        ctx.store,
        event_kind="llm",
        project_id=ctx.project_id,
        user_id=ctx.user_id,
        run_id=ctx.run_id,
        model=model,
        tier=tier,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        metadata=metadata,
    )


def compute_budget_status(
    *,
    project_id: str,
    month: str,
    tokens_used: int,
    monthly_token_budget: int,
    warn_at_percent: int,
) -> BudgetStatus:
    """Compute warning/exceeded flags; `monthly_token_budget <= 0` means unlimited."""
    limit = max(0, int(monthly_token_budget))
    used = max(0, int(tokens_used))
    if limit == 0:
        return BudgetStatus(
            project_id=project_id,
            month=month,
            tokens_used=used,
            monthly_token_budget=0,
            percent_used=0.0,
            warn_at_percent=warn_at_percent,
            warn=False,
            exceeded=False,
        )
    percent = round(used * 100.0 / limit, 1)
    return BudgetStatus(
        project_id=project_id,
        month=month,
        tokens_used=used,
        monthly_token_budget=limit,
        percent_used=percent,
        warn_at_percent=warn_at_percent,
        warn=percent >= warn_at_percent,
        exceeded=used >= limit,
    )


async def check_project_budget(
    store: UsageStore,
    settings: Settings,
    project_id: str,
    *,
    month: str | None = None,
    limits: RuntimeLimitsConfig | None = None,
) -> BudgetStatus:
    """Return current monthly LLM token budget status for `project_id`."""
    del settings
    from vernier_contracts.settings_v2 import RuntimeLimitsConfig as _Limits

    cfg = limits or _Limits()
    target_month = month or current_month_utc()
    override = await store.get_project_monthly_budget(project_id)
    effective_limit = (
        cfg.default_org_monthly_tokens if override is None else int(override)
    )
    used = await store.sum_project_tokens_for_month(project_id, target_month)
    return compute_budget_status(
        project_id=project_id,
        month=target_month,
        tokens_used=used,
        monthly_token_budget=effective_limit,
        warn_at_percent=cfg.warn_at_percent,
    )


def compute_user_budget_status(
    *,
    user_id: str,
    month: str,
    tokens_used: int,
    monthly_token_limit: int,
    usd_used: float,
    monthly_usd_limit: float,
    warn_at_percent: int,
) -> UserBudgetStatus:
    """Compute per-user warning/exceeded flags; `0` means unlimited for either dimension."""
    tok_lim = max(0, int(monthly_token_limit))
    tok_used = max(0, int(tokens_used))
    usd_lim = max(0.0, float(monthly_usd_limit))
    usd_spent = max(0.0, float(usd_used))
    tok_pct = round(tok_used * 100.0 / tok_lim, 1) if tok_lim > 0 else 0.0
    usd_pct = round(usd_spent * 100.0 / usd_lim, 1) if usd_lim > 0 else 0.0
    tok_exceeded = tok_lim > 0 and tok_used >= tok_lim
    usd_exceeded = usd_lim > 0 and usd_spent >= usd_lim
    exceeded_reason: Literal["tokens", "usd"] | None = (
        "tokens" if tok_exceeded else ("usd" if usd_exceeded else None)
    )
    return UserBudgetStatus(
        user_id=user_id,
        month=month,
        tokens_used=tok_used,
        monthly_token_limit=tok_lim,
        token_percent_used=tok_pct,
        usd_used=round(usd_spent, 6),
        monthly_usd_limit=round(usd_lim, 4),
        usd_percent_used=usd_pct,
        warn_at_percent=warn_at_percent,
        warn=(
            (tok_lim > 0 and tok_pct >= warn_at_percent)
            or (usd_lim > 0 and usd_pct >= warn_at_percent)
        ),
        exceeded=tok_exceeded or usd_exceeded,
        exceeded_reason=exceeded_reason,
    )


async def check_user_budget(
    store: UsageStore,
    limits: RuntimeLimitsConfig,
    user_id: str,
    *,
    month: str | None = None,
) -> UserBudgetStatus:
    """Return monthly token/USD budget status for `user_id` (NULL inherits org defaults)."""
    target_month = month or current_month_utc()
    user_row = await store.get_local_user_by_id(user_id)
    tok_override = user_row.get("monthly_token_limit") if user_row else None
    usd_override = user_row.get("monthly_usd_limit") if user_row else None
    eff_tok = (
        limits.default_user_monthly_tokens if tok_override is None else int(tok_override)
    )
    eff_usd = (
        limits.default_user_monthly_usd if usd_override is None else float(usd_override)
    )
    tok_used, usd_used = await store.sum_user_usage_for_month(user_id, target_month)
    return compute_user_budget_status(
        user_id=user_id,
        month=target_month,
        tokens_used=tok_used,
        monthly_token_limit=eff_tok,
        usd_used=usd_used,
        monthly_usd_limit=eff_usd,
        warn_at_percent=limits.warn_at_percent,
    )
