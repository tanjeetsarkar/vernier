"""Run the real workbench for browser tests with fixture-only public acquisition."""

import asyncio
import json

import uvicorn

from omni_bi.api.app import create_app
from omni_bi.config import Settings
from omni_bi.services import build_services
from tests.helpers import Route, fake_fetcher

PAYWALL = """
<html><head><meta property="og:title" content="Regional service bulletin">
<script type="application/ld+json">{"isAccessibleForFree": false}</script></head>
<body><article>Subscriber-only fixture</article></body></html>
"""
ROUTES: dict[str, Route] = {
    "https://news.example.com/subscriber-bulletin": (
        200,
        {"content-type": "text/html"},
        PAYWALL.encode(),
    ),
    "https://data.sec.gov/submissions/CIK0000000123.json": (
        200,
        {"content-type": "application/json"},
        json.dumps(
            {
                "cik": "123",
                "name": "Metro Service Cooperative",
                "sic": "4789",
                "sicDescription": "Transportation Services",
            }
        ).encode(),
    ),
}


async def serve() -> None:
    settings = Settings(
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        harness_mode="inprocess",
    )
    services = await build_services(
        settings,
        fetcher=fake_fetcher(ROUTES, dns={"data.sec.gov": "93.184.216.36"}),
    )
    try:
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(services=services),
                host=settings.omni_host,
                port=settings.omni_port,
            )
        )
        await server.serve()
    finally:
        await services.close()


if __name__ == "__main__":
    asyncio.run(serve())
