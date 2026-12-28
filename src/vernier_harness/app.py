"""FastAPI health/readiness entrypoint managing the `HarnessOrchestrator` consumer lifecycle."""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import redis.asyncio as aioredis
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from vernier_harness import __version__
from vernier_harness.config import HarnessSettings
from vernier_harness.llm import build_harness_llm
from vernier_harness.orchestrator import HarnessOrchestrator
from vernier_harness.pg_store import HarnessPgStore

log = logging.getLogger(__name__)


def create_harness_app(settings: HarnessSettings | None = None) -> FastAPI:
    cfg = settings or HarnessSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.omni_database_url is None:
            raise ValueError("vernier-harness requires OMNI_DATABASE_URL")
        if cfg.redis_url is None:
            raise ValueError("vernier-harness requires REDIS_URL")

        pg = await HarnessPgStore.create(
            cfg.omni_database_url.get_secret_value(),
            min_size=cfg.pg_pool_min_size,
            max_size=cfg.pg_pool_max_size,
        )
        redis_client = aioredis.from_url(cfg.redis_url.get_secret_value())
        llm = build_harness_llm(cfg)
        orchestrator = HarnessOrchestrator(
            settings=cfg, pg=pg, redis_client=redis_client, llm=llm
        )
        app.state.pg = pg
        app.state.redis = redis_client
        app.state.orchestrator = orchestrator

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, orchestrator.request_stop)

        consumer_task = asyncio.create_task(orchestrator.run(), name="harness-orchestrator")
        log.info("vernier-harness started (pod=%s, core=%s)", cfg.pod_name, cfg.core_internal_url)
        try:
            yield
        finally:
            orchestrator.request_stop()
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(consumer_task, timeout=35.0)
            await redis_client.aclose()
            await pg.close()

    app = FastAPI(title="vernier-harness", version=__version__, lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "pod": cfg.pod_name}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        pg: HarnessPgStore | None = getattr(app.state, "pg", None)
        redis_client = getattr(app.state, "redis", None)
        pg_ok = False
        redis_ok = False
        if pg is not None:
            try:
                pg_ok = await pg.ping()
            except Exception:
                pg_ok = False
        if redis_client is not None:
            try:
                redis_ok = bool(await redis_client.ping())
            except Exception:
                redis_ok = False
        ready = pg_ok and redis_ok
        return JSONResponse(
            status_code=200 if ready else 503,
            content={
                "status": "ready" if ready else "not_ready",
                "db": "ok" if pg_ok else "error",
                "redis": "ok" if redis_ok else "error",
            },
        )

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = HarnessSettings()
    uvicorn.run(
        create_harness_app(cfg),
        host=cfg.harness_health_host,
        port=cfg.harness_health_port,
    )


if __name__ == "__main__":
    main()
