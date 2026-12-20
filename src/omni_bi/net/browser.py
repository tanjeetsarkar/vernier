"""Optional isolated SPA rendering; Chromium never fetches its own resources."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import httpx

from omni_bi.net.acquisition import origin_for
from omni_bi.net.egress import EgressError, FetchResult

if TYPE_CHECKING:
    from playwright.async_api import Route, WebSocketRoute  # pyright: ignore[reportMissingImports]

    from omni_bi.net.acquisition import AcquisitionPipeline

log = logging.getLogger(__name__)
MAX_RESOURCES = 12


async def render_page(initial: FetchResult, pipeline: AcquisitionPipeline) -> FetchResult | None:
    try:
        from playwright.async_api import Error, async_playwright  # pyright: ignore[reportMissingImports]
    except ImportError:
        log.warning("SPA rendering needs omni-bi[playwright] and a Chromium installation")
        return None
    try:
        async with asyncio.timeout(15), async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                chromium_sandbox=True,
                args=[
                    "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--disable-background-networking",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                ],
            )
            try:
                context = await browser.new_context(offline=True, service_workers="block")
                page = await context.new_page()
                origin = origin_for(httpx.URL(initial.url))
                resources = 0
                blocked: FetchResult | None = None

                async def route_resource(route: Route) -> None:
                    nonlocal resources, blocked
                    req = route.request
                    if blocked or req.method != "GET" or origin_for(httpx.URL(req.url)) != origin:
                        await route.abort()
                        return
                    if req.is_navigation_request():
                        if req.frame == page.main_frame and req.url == initial.url:
                            await route.fulfill(
                                status=200, body=initial.body, content_type=initial.content_type
                            )
                        else:
                            await route.abort()
                        return
                    if resources >= MAX_RESOURCES or req.resource_type not in {
                        "script",
                        "xhr",
                        "fetch",
                    }:
                        await route.abort()
                        return
                    resources += 1
                    try:
                        fetched, reason = await pipeline.browser_resource(req.url, origin)
                    except (EgressError, httpx.RequestError):
                        await route.abort()
                        return
                    if reason or fetched.status_code != 200:
                        if fetched.status_code in {401, 402, 403, 429} or reason == "challenge":
                            blocked = fetched
                        await route.abort()
                        return
                    await route.fulfill(
                        status=200, body=fetched.body, content_type=fetched.content_type
                    )

                async def close_socket(socket: WebSocketRoute) -> None:
                    await socket.close()

                await context.route_web_socket("**/*", close_socket)
                await context.route("**/*", route_resource)
                await page.goto(initial.url, wait_until="load", timeout=12_000)
                if blocked is not None:
                    return blocked
                markup = await page.content()
                body = markup.encode()
                if len(body) > pipeline.fetcher.max_bytes:
                    raise EgressError("rendered page exceeds the byte cap")
                return FetchResult(initial.url, 200, "text/html", body, initial.redirects)
            finally:
                await browser.close()
    except (Error, TimeoutError) as exc:
        log.warning("SPA rendering unavailable: %s", type(exc).__name__)
        return None
