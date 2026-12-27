"""Unauthenticated liveness (`/healthz`) and readiness (`/readyz`) probe endpoints."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from omni_bi import __version__
from omni_bi.config import Settings
from omni_bi.models import utcnow

router = APIRouter(tags=["system"])


def _llm_models_url(settings: Settings) -> str:
    base = (
        "https://openrouter.ai/api/v1"
        if settings.llm_provider == "openrouter"
        else settings.llm_base_url
    )
    return f"{base.rstrip('/')}/models"


async def _check_llm(settings: Settings) -> str:
    if not settings.omni_readyz_check_llm or settings.llm_provider == "mock":
        return "skipped"
    headers: dict[str, str] = {}
    api_key = settings.llm_api_key.strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(_llm_models_url(settings), headers=headers)
        return "ok" if 200 <= response.status_code < 300 else "unreachable"
    except httpx.HTTPError:
        return "unreachable"


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Process liveness check."""
    return {"status": "ok", "version": __version__}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Readiness check: database connectivity, optional worker heartbeat, and optional LLM probe."""
    services = getattr(request.app.state, "services", None)
    if services is None:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "db": "unavailable",
                "worker": "unknown",
                "worker_age_seconds": None,
                "llm": "skipped",
            },
        )

    settings: Settings = services.settings
    try:
        db_ok = await services.store.ping()
    except Exception:
        db_ok = False

    worker_state = "missing"
    worker_age_seconds: float | None = None
    if db_ok:
        try:
            heartbeat = await services.store.get_worker_heartbeat()
        except Exception:
            heartbeat = None
            worker_state = "error"
        else:
            if heartbeat is not None:
                worker_age_seconds = round(max(0.0, (utcnow() - heartbeat).total_seconds()), 3)
                worker_state = (
                    "ok" if worker_age_seconds < settings.worker_heartbeat_ttl_seconds else "stale"
                )
    else:
        worker_state = "unknown"

    llm_state = await _check_llm(settings)
    bus = getattr(services, "bus", None)
    redis_ping = getattr(bus, "ping", None)
    if callable(redis_ping):
        try:
            ping_fn = cast(Callable[[], Awaitable[bool]], redis_ping)
            redis_ok = bool(await ping_fn())
        except Exception:
            redis_ok = False
        redis_state = "ok" if redis_ok else "error"
    else:
        redis_ok = True
        redis_state = "skipped"

    worker_ok = (not settings.omni_readyz_require_worker) or (worker_state == "ok")
    ready = db_ok and worker_ok and redis_ok and (llm_state != "unreachable")

    content: dict[str, str | float | None] = {
        "status": "ready" if ready else "not_ready",
        "db": "ok" if db_ok else "error",
        "worker": worker_state,
        "worker_age_seconds": worker_age_seconds,
        "llm": llm_state,
    }
    if redis_state != "skipped":
        content["redis"] = redis_state

    return JSONResponse(status_code=200 if ready else 503, content=content)
