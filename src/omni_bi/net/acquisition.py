"""Acquire public information without treating a publisher block as a fallback trigger."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx

from omni_bi.acquisition_models import BlockReason, FreeMetadata
from omni_bi.net.egress import MAX_REDIRECTS, EgressError, FetchResult, SafeFetcher, redirect_url
from omni_bi.net.extract import article_text, is_html, is_spa, response_block, structured_metadata
from omni_bi.net.http_cache import AcquisitionCache
from omni_bi.net.politeness import PoliteHttp

AcquisitionKind = Literal["page", "feed", "api"]
ApiRoute = Callable[[httpx.URL], Awaitable[FetchResult]]
Renderer = Callable[[FetchResult], Awaitable[FetchResult | None]]


class AcquisitionError(ValueError):
    """An allowed destination did not yield a usable acquisition response."""


class ProviderBlocked(EgressError):
    """A configured provider returned an access block rather than an ordinary failure."""


@dataclass
class Acquired:
    snapshot: FetchResult
    metadata: FreeMetadata = field(default_factory=FreeMetadata)
    text: str = ""
    blocked: BlockReason | None = None
    method: Literal["http", "feed", "api", "browser", "reader"] = "http"
    secondary_snapshot: FetchResult | None = None


class AcquisitionPipeline:
    def __init__(
        self,
        fetcher: SafeFetcher,
        cache_path: Path,
        user_agent: str,
        *,
        browser_enabled: bool = False,
        http: PoliteHttp | None = None,
        renderer: Renderer | None = None,
    ) -> None:
        self.fetcher = fetcher
        self.http = http if http is not None else PoliteHttp(fetcher, user_agent)
        self.browser_enabled = browser_enabled
        self.renderer = renderer
        self.api_routes: dict[str, ApiRoute] = {}
        self._cache = AcquisitionCache(cache_path, self._send_cached_hop)

    async def _send_cached_hop(self, url: str, headers: dict[str, str]) -> FetchResult:
        rules = await self.http.rules_for(httpx.URL(url))
        delay = rules.rules.crawl_delay(self.http.user_agent) if rules.rules is not None else None
        return await self.http.send(url, headers, delay=delay or 0)

    async def _fetch_page(
        self,
        url: str,
        *,
        same_origin: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[FetchResult, BlockReason | None]:
        redirects: list[str] = []
        req_headers = {"user-agent": self.http.user_agent, **(extra_headers or {})}
        for _ in range(MAX_REDIRECTS + 1):
            target = (await self.fetcher.validate(url)).copy_with(fragment=None)
            url = str(target)
            if same_origin is not None and origin_for(target) != same_origin:
                raise EgressError("browser subresource redirected off origin")
            rules = await self.http.rules_for(target)
            if not rules.allows(url, self.http.user_agent):
                denied = FetchResult(url, rules.status, "", b"", redirects)
                return denied, "rate_limited" if rules.status == 429 else "robots_denied"
            fetched = await self._cache.fetch(url, req_headers)
            fetched.redirects = redirects
            location = redirect_url(fetched)
            path = httpx.URL(location).path if location else target.path
            if reason := response_block(fetched, path):
                return fetched, reason
            if location is None:
                return fetched, None
            redirects.append(location)
            url = location
        raise EgressError(f"too many redirects (>{MAX_REDIRECTS})")

    async def acquire(
        self,
        url: str,
        *,
        kind: AcquisitionKind = "page",
        extra_headers: dict[str, str] | None = None,
    ) -> Acquired:
        try:
            async with asyncio.timeout(self.fetcher.timeout_seconds):
                return await self._acquire(url, kind, extra_headers=extra_headers)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise AcquisitionError("public acquisition timed out") from exc
        except httpx.RequestError as exc:
            raise AcquisitionError(f"public acquisition failed ({type(exc).__name__})") from exc

    async def _acquire(
        self,
        url: str,
        kind: AcquisitionKind,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> Acquired:
        target = await self.fetcher.validate(url)
        api = self.api_routes.get(target.host) if kind == "page" else None
        if api is not None:
            fetched = await api(target)
            result = await asyncio.to_thread(_extract, fetched, response_block(fetched), False)
            result.method = "api"
            return result
        fetched, block = await self._fetch_page(str(target), extra_headers=extra_headers)
        result = await asyncio.to_thread(_extract, fetched, block, kind == "page")
        result.method = "feed" if kind == "feed" else "api" if kind == "api" else "http"
        if not (
            kind == "page"
            and self.browser_enabled
            and result.blocked is None
            and fetched.status_code == 200
            and is_html(fetched)
            and len(result.text) < 200
            and is_spa(fetched.text)
        ):
            return result
        if self.renderer is not None:
            rendered = await self.renderer(fetched)
        else:
            from omni_bi.net.browser import render_page

            rendered = await render_page(fetched, self)
        if rendered is None:
            return result
        updated = await asyncio.to_thread(_extract, rendered, response_block(rendered), True)
        if updated.blocked is not None or len(updated.text) > len(result.text):
            updated.method = "browser"
            updated.secondary_snapshot = fetched
            return updated
        return result

    async def browser_resource(
        self, url: str, origin: str
    ) -> tuple[FetchResult, BlockReason | None]:
        return await self._fetch_page(url, same_origin=origin)

    async def provider_request(
        self, url: str, *, headers: dict[str, str], payload: object = None
    ) -> FetchResult:
        # Provider credentials never follow redirects or enter the shared HTTP cache.
        try:
            async with asyncio.timeout(self.fetcher.timeout_seconds):
                target = await self.fetcher.validate(url)
                result = await self.http.send(str(target), headers, payload=payload)
        except (TimeoutError, httpx.RequestError) as exc:
            raise EgressError(f"configured provider request failed ({type(exc).__name__})") from exc
        if response_block(result) is not None:
            raise ProviderBlocked(f"provider returned HTTP {result.status_code}")
        if result.status_code != 200:
            raise EgressError(f"provider returned HTTP {result.status_code}")
        return result

    async def close(self) -> None:
        await self._cache.close()


def origin_for(url: httpx.URL) -> str:
    return str(url.copy_with(path="/", query=None, fragment=None))


def _extract(fetched: FetchResult, block: BlockReason | None, article: bool) -> Acquired:
    metadata, paywall = (
        structured_metadata(fetched.text, fetched.url)
        if is_html(fetched)
        else (FreeMetadata(), False)
    )
    if block or paywall:
        return Acquired(fetched, metadata, blocked=block or "paywall")
    if fetched.status_code != 200:
        raise AcquisitionError(f"fetch failed with HTTP {fetched.status_code}")
    text = ""
    if article:
        if is_html(fetched):
            text = article_text(fetched.text, fetched.url, metadata)
        elif fetched.content_type.lower().startswith("text/plain"):
            text = fetched.text.strip()
    return Acquired(fetched, metadata, text)
