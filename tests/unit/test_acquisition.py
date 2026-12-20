"""Offline acquisition policy gates using the real bounded HTTP and SQLite cache path."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from omni_bi.net.acquisition import AcquisitionPipeline, Renderer
from omni_bi.net.egress import EgressError, FetchResult, SafeFetcher
from omni_bi.net.politeness import PoliteHttp, retry_after
from omni_bi.net.providers import KeyedSearchProvider, read_public_page

ORIGIN = "https://news.example.com"
PAGE = f"{ORIGIN}/article"
BODY = (
    b"<html><article><p>Verified report: local shipping volume grew in March.</p></article></html>"
)
SPA = b'<html><body><div id="root"></div><script src="/app.js"></script></body></html>'


class FakeClock:
    now = 0.0

    def read(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.now += delay


def setup(
    cache_path: Path,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    renderer: Renderer | None = None,
    clock: FakeClock | None = None,
) -> AcquisitionPipeline:
    fetcher = SafeFetcher(
        resolver=lambda _: ["93.184.216.34"], transport=httpx.MockTransport(handler)
    )
    clock = clock or FakeClock()
    http = PoliteHttp(fetcher, "VernierTest/1", clock=clock.read, sleep=clock.sleep)
    return AcquisitionPipeline(
        fetcher,
        cache_path,
        http.user_agent,
        http=http,
        browser_enabled=renderer is not None,
        renderer=renderer,
    )


def html(raw: bytes, status: int = 200, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status, content=raw, headers={"content-type": "text/html", **(headers or {})}
    )


@pytest.mark.parametrize("robots_status", [200, 503])
async def test_robots_denial_does_not_request_blocked_url(
    tmp_path: Path, robots_status: int
) -> None:
    requested: list[str] = []

    def send(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        assert request.headers["user-agent"] == "VernierTest/1"
        return httpx.Response(robots_status, text="User-agent: VernierTest\nDisallow: /article\n")

    service = setup(tmp_path / "http.db", send)
    try:
        result = await service.acquire(PAGE)
        assert result.blocked == "robots_denied" and not result.text
        assert result.snapshot.body == b""
        assert requested == [f"{ORIGIN}/robots.txt"]
    finally:
        await service.close()


async def test_every_redirect_is_checked_by_egress_and_robots(tmp_path: Path) -> None:
    requested: list[str] = []

    def send(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if url == PAGE:
            return httpx.Response(302, headers={"location": "https://public.example.org/deny"})
        if request.url.path == "/private":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/"})
        if url == "https://public.example.org/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /deny\n")
        assert url == f"{ORIGIN}/robots.txt"
        return httpx.Response(404)

    service = setup(tmp_path / "http.db", send)
    try:
        result = await service.acquire(PAGE)
        assert result.blocked == "robots_denied"
        assert result.snapshot.url == "https://public.example.org/deny"
        with pytest.raises(EgressError, match="not public"):
            await service.acquire(f"{ORIGIN}/private")
        assert requested == [
            f"{ORIGIN}/robots.txt",
            PAGE,
            "https://public.example.org/robots.txt",
            f"{ORIGIN}/private",
        ]
    finally:
        await service.close()


@pytest.mark.parametrize(
    ("validator", "conditional", "value"),
    [
        ("etag", "if-none-match", '"version1"'),
        ("last-modified", "if-modified-since", "Wed, 15 Jan 2025 13:00:00 GMT"),
    ],
)
async def test_revalidation_reuses_raw_response_after_reopen(
    tmp_path: Path, validator: str, conditional: str, value: str
) -> None:
    requests: list[str | None] = []

    def send(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        requests.append(request.headers.get(conditional))
        if len(requests) == 2:
            return httpx.Response(304, headers={validator: value})
        return html(BODY, headers={validator: value, "cache-control": "max-age=0"})

    database = tmp_path / "http.db"
    service = setup(database, send)
    first = await service.acquire(PAGE, kind="feed")
    await service.close()
    reopened = setup(database, send)
    try:
        second = await reopened.acquire(PAGE, kind="feed")
        assert second.snapshot.body == first.snapshot.body == BODY
        assert second.snapshot.status_code == 200
        assert requests == [None, value]
    finally:
        await reopened.close()


@pytest.mark.parametrize(
    ("status", "headers", "markup", "reason"),
    [
        (401, {}, BODY, "auth_required"),
        (402, {}, BODY, "paywall"),
        (403, {"cf-mitigated": "challenge"}, SPA, "challenge"),
        (200, {"cf-mitigated": "challenge"}, SPA, "challenge"),
        (200, {}, b"<script>window._cf_chl_opt={}</script>" + SPA, "challenge"),
        (302, {"location": "/account/signin"}, b"", "paywall"),
        (
            200,
            {},
            b'<script type="application/ld+json">{"headline":"The News",'
            b'"isAccessibleForFree":"False"}</script>' + SPA,
            "paywall",
        ),
        (
            200,
            {},
            b'<div itemscope itemtype="https://schema.org/NewsArticle">'
            b'<meta itemprop="isAccessibleForFree" content="false"></div>' + SPA,
            "paywall",
        ),
    ],
)
async def test_blocked_response_is_not_extracted_or_rendered(
    tmp_path: Path, status: int, headers: dict[str, str], markup: bytes, reason: str
) -> None:
    def send(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert str(request.url) == PAGE
        return html(markup, status, headers=headers)

    async def render(_: FetchResult) -> FetchResult:
        pytest.fail("renderer must never be called for blocked pages")

    service = setup(tmp_path / "http.db", send, renderer=render)
    try:
        result = await service.acquire(PAGE)
        assert result.blocked == reason and result.text == ""
        if b"The News" in markup:
            assert result.metadata.title == "The News"
    finally:
        await service.close()


async def test_reader_only_receives_an_explicit_eligible_public_url(tmp_path: Path) -> None:
    sent: list[dict[str, str]] = []

    def send(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "r.jina.ai":
            assert request.method == "POST"
            sent.append(json.loads(request.content))
            return httpx.Response(
                200, json={"data": {"url": PAGE, "content": "Verified public text."}}
            )
        return html(SPA)

    service = setup(tmp_path / "http.db", send)
    try:
        direct = await service.acquire(PAGE)
        result = await read_public_page(service, direct, "jina", SecretStr("fixture-key"))
        assert result.text == "Verified public text." and result.method == "reader"
        assert result.snapshot.body == SPA and result.secondary_snapshot is not None
        private_query = await service.acquire(f"{PAGE}?token=private")
        with pytest.raises(EgressError, match="not eligible"):
            await read_public_page(service, private_query, "jina", SecretStr("fixture-key"))
        assert sent == [{"url": PAGE}]
    finally:
        await service.close()


async def test_keyed_search_does_not_forward_credentials_on_redirect(tmp_path: Path) -> None:
    requested: list[str] = []

    def send(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        assert request.headers["authorization"] == "Bearer fixture-key"
        return httpx.Response(307, headers={"location": "https://public.example.org/"})

    service = setup(tmp_path / "http.db", send)
    try:
        provider = KeyedSearchProvider("tavily", SecretStr("fixture-key"), service)
        with pytest.raises(EgressError, match="HTTP 307"):
            await provider.search("city transit schedules", 4)
        assert requested == ["https://api.tavily.com/search"]
    finally:
        await service.close()


async def test_retry_after_and_cooldown(tmp_path: Path) -> None:
    now = datetime(2025, 1, 15, 13, tzinfo=UTC)
    assert retry_after("Wed, 15 Jan 2025 13:00:03 GMT", now) == 3
    assert retry_after("3", now) == 3
    assert retry_after("invalid", now) is None
    clock = FakeClock()
    times: list[float] = []

    def send(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        times.append(clock.now)
        return html(SPA, 429, headers={"retry-after": "3" if len(times) == 1 else "60"})

    async def render(_: FetchResult) -> FetchResult:
        pytest.fail("persistent rate limits cannot trigger fallback")

    service = setup(tmp_path / "http.db", send, clock=clock, renderer=render)
    try:
        assert (await service.acquire(PAGE)).blocked == "rate_limited"
        assert (await service.acquire(f"{ORIGIN}/other")).blocked == "rate_limited"
        assert times == [1, 4]
    finally:
        await service.close()


async def test_only_successful_short_spa_uses_opt_in_renderer(tmp_path: Path) -> None:
    def send(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return html(SPA if str(request.url) == PAGE else BODY)

    rendered = []

    async def render(snapshot: FetchResult) -> FetchResult:
        rendered.append(snapshot.url)
        return FetchResult(snapshot.url, 200, "text/html", BODY)

    service = setup(tmp_path / "http.db", send, renderer=render)
    try:
        result = await service.acquire(PAGE)
        assert result.method == "browser" and "shipping" in result.text
        assert result.secondary_snapshot is not None and result.secondary_snapshot.body == SPA
        assert (await service.acquire(f"{ORIGIN}/regular")).method == "http"
        assert rendered == [PAGE]
    finally:
        await service.close()
