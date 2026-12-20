"""Opt-in public web search: provider protocol, SearXNG implementation, and query minimization.

Only a minimized public query ever leaves the workspace: URLs, emails, IP addresses, long
numbers, secret-looking tokens, and workspace-private identifiers (dataset/column names) are
removed first. If nothing safe remains, the search is skipped and the reason is shown.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from time import monotonic
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from omni_bi.net.acquisition import ProviderBlocked
from omni_bi.net.egress import EgressError, FetchResult
from omni_bi.telemetry import SourceOutcome, named_source_key, observe_source_call, rank_sources

if TYPE_CHECKING:
    from omni_bi.plugins.protocols import PluginContext

MAX_QUERY_WORDS = 12
MAX_QUERY_CHARS = 120

_URL_RE = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_LONG_NUM_RE = re.compile(r"\b\d[\d,._-]{5,}\b")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_'&.-]*")
_BLOCKED_STATUS = {401, 402, 403, 429}


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str = ""

    @property
    def domain(self) -> str:
        return urlparse(self.url).hostname or ""


class MinimizedQuery(BaseModel):
    query: str | None
    removed: list[str]


class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, max_results: int) -> list[SearchResult]: ...


def source_exception_outcome(exc: BaseException) -> SourceOutcome:
    if isinstance(exc, ProviderBlocked) or (
        isinstance(exc, httpx.HTTPStatusError)
        and (
            exc.response.status_code in _BLOCKED_STATUS
            or (exc.response.status_code == 503 and "retry-after" in exc.response.headers)
        )
    ):
        return "blocked"
    return "failure"


async def ranked_search_providers(ctx: PluginContext) -> list[SearchProvider]:
    if not ctx.web_search_effective:
        return []
    rows = (
        await ctx.telemetry.list_source_telemetry(ctx.project_id)
        if ctx.telemetry is not None
        else []
    )
    return rank_sources(
        ctx.configured_search_providers,
        rows,
        lambda provider: named_source_key("provider", provider.name),
    )


async def select_search_provider(
    ctx: PluginContext, requested: str | None = None
) -> SearchProvider | None:
    if not ctx.web_search_effective:
        return None
    if requested is not None:
        return next((p for p in ctx.configured_search_providers if p.name == requested), None)
    ranked = await ranked_search_providers(ctx)
    return ranked[0] if ranked else None


async def search_with_telemetry(
    ctx: PluginContext, provider: SearchProvider, query: str, limit: int
) -> list[SearchResult]:
    started = monotonic()
    key = named_source_key("provider", provider.name)
    outcome: SourceOutcome = "failure"
    try:
        results = await provider.search(query, limit)
        if key is not None:
            for result in results:
                ctx.search_lead_sources.setdefault(result.url, key)
        outcome = "success"
        return results
    except Exception as exc:
        outcome = source_exception_outcome(exc)
        raise
    finally:
        await observe_source_call(
            ctx.telemetry, ctx.project_id, key, outcome, started, run_id=ctx.run_id
        )


def _secret_like(token: str) -> bool:
    return (
        len(token) >= 20 and bool(re.search(r"\d", token)) and bool(re.search(r"[A-Za-z]", token))
    )


def minimize_query(text: str, private_terms: Iterable[str] = ()) -> MinimizedQuery:
    removed: list[str] = []
    for label, pattern in (
        ("url", _URL_RE),
        ("email", _EMAIL_RE),
        ("ip address", _IP_RE),
        ("long number", _LONG_NUM_RE),
    ):
        if pattern.search(text):
            removed.append(label)
            text = pattern.sub(" ", text)
    private = {t.lower() for t in private_terms if len(t) > 2}
    words: list[str] = []
    for word in _WORD_RE.findall(text):
        clean = word.strip(".-'")
        if not clean:
            continue
        if _secret_like(clean):
            removed.append("secret-like token")
            continue
        if clean.lower() in private or ("_" in word):
            removed.append("workspace identifier")
            continue
        words.append(clean)
    query = " ".join(words[:MAX_QUERY_WORDS])[:MAX_QUERY_CHARS].strip()
    if len(words) > MAX_QUERY_WORDS:
        removed.append("extra words")
    return MinimizedQuery(query=query if len(words) >= 2 else None, removed=sorted(set(removed)))


class SearxngProvider:
    """Queries a SearXNG instance's JSON API (self-hostable; no API key)."""

    name = "searxng"

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        public_get: Callable[[str], Awaitable[FetchResult]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self.public_get = public_get

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        url = httpx.URL(f"{self.base_url}/search").copy_merge_params(
            {"q": query, "format": "json", "safesearch": 1}
        )
        if self.public_get is not None:
            fetched = await self.public_get(str(url))
            response = httpx.Response(200, content=fetched.body)
        else:
            # A configured loopback SearXNG instance is a trusted local service, not a web target.
            async with httpx.AsyncClient(
                transport=self.transport, timeout=self.timeout_seconds, trust_env=False
            ) as client:
                response = await client.get(url, follow_redirects=False)
                response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or not isinstance(items := body.get("results"), list):
            raise EgressError("invalid SearXNG response")
        results: list[SearchResult] = []
        for item in items[:max_results]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url", ""))
            if url.startswith(("http://", "https://")):
                results.append(
                    SearchResult(
                        title=str(item.get("title", url))[:200],
                        url=url,
                        snippet=str(item.get("content", ""))[:400],
                    )
                )
        return results
