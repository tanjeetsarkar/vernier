"""Per-domain requests and per-origin robots rules for public acquisition."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from protego import Protego

from omni_bi.net.egress import EgressError, FetchResult, SafeFetcher, redirect_url

MAX_RETRY_WAIT = 5.0
ROBOTS_TTL_SECONDS = 300
MAX_TRACKED_DOMAINS = 1024


def retry_after(value: str | None, now: datetime | None = None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return min(float(value), 86_400)
    try:
        parsed = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (parsed - (now or datetime.now(UTC))).total_seconds())


@dataclass
class Robots:
    rules: Protego | None
    status: int
    refresh_at: float

    def allows(self, url: str, user_agent: str) -> bool:
        return self.rules is not None and self.rules.can_fetch(url, user_agent)


class PoliteHttp:
    def __init__(
        self,
        fetcher: SafeFetcher,
        user_agent: str,
        *,
        interval: float = 1.0,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.fetcher = fetcher
        self.user_agent = user_agent
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._ready: dict[str, float] = {}
        self._robots: OrderedDict[str, Robots] = OrderedDict()
        self._robots_locks = [asyncio.Lock() for _ in range(32)]

    def _now(self) -> float:
        return self._clock() if self._clock is not None else asyncio.get_running_loop().time()

    async def send(
        self, url: str, headers: dict[str, str], *, delay: float = 0, payload: object = None
    ) -> FetchResult:
        domain = httpx.URL(url).host.lower()

        async def attempt() -> tuple[FetchResult | None, float | None]:
            while (wait := self._ready.get(domain, 0) - self._now()) > 0:
                if wait > MAX_RETRY_WAIT:
                    return None, None
                await self._sleep(wait)
            now = self._now()
            if domain not in self._ready and len(self._ready) >= MAX_TRACKED_DOMAINS:
                self._ready = {key: until for key, until in self._ready.items() if until > now}
                if len(self._ready) >= MAX_TRACKED_DOMAINS:
                    raise EgressError("public acquisition is at its domain limit")
            self._ready[domain] = now + max(self.interval, delay)
            result = await self.fetcher.request_once(
                url, headers={**headers, "user-agent": self.user_agent}, payload=payload
            )
            pause = (
                retry_after(result.headers.get("retry-after"))
                if result.status_code in {429, 503}
                else None
            )
            if pause is not None:
                self._ready[domain] = max(self._ready[domain], self._now() + pause)
            return result, pause

        result, pause = await attempt()
        if result is None:
            return FetchResult(url, 429, "", b"")
        if payload is None and pause is not None and pause <= MAX_RETRY_WAIT:
            retried, _ = await attempt()
            if retried is not None:
                return retried
        return result

    async def rules_for(self, target: httpx.URL) -> Robots:
        origin = str(target.copy_with(path="/robots.txt", query=None, fragment=None))
        lock = self._robots_locks[hash(origin) % len(self._robots_locks)]
        async with lock:
            existing = self._robots.get(origin)
            if existing is not None and self._now() < existing.refresh_at:
                self._robots.move_to_end(origin)
                return existing
            try:
                result = await self._get_robots(origin)
            except (EgressError, httpx.RequestError):
                result = FetchResult(origin, 503, "", b"")
            parser = None
            if result.status_code in {404, 410}:
                parser = Protego.parse("")
            elif result.status_code == 200 and "html" not in result.content_type.lower():
                parser = Protego.parse(result.text[:512_000])
            rules = Robots(parser, result.status_code, self._now() + ROBOTS_TTL_SECONDS)
            self._robots[origin] = rules
            self._robots.move_to_end(origin)
            if len(self._robots) > MAX_TRACKED_DOMAINS:
                self._robots.popitem(last=False)
            return rules

    async def _get_robots(self, url: str) -> FetchResult:
        parsed = httpx.URL(url)
        origin = (parsed.scheme, parsed.netloc)
        for _ in range(6):
            result = await self.send(url, {})
            if (redirect := redirect_url(result)) is None:
                return result
            target = httpx.URL(redirect)
            if (target.scheme, target.netloc) != origin:
                raise EgressError("robots.txt redirected to a different origin")
            url = redirect
        raise EgressError("too many robots.txt redirects")
