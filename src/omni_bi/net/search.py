"""Opt-in public web search: provider protocol, SearXNG implementation, and query minimization.

Only a minimized public query ever leaves the workspace: URLs, emails, IP addresses, long
numbers, secret-looking tokens, and workspace-private identifiers (dataset/column names) are
removed first. If nothing safe remains, the search is skipped and the reason is shown.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

MAX_QUERY_WORDS = 12
MAX_QUERY_CHARS = 120

_URL_RE = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_LONG_NUM_RE = re.compile(r"\b\d[\d,._-]{5,}\b")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_'&.-]*")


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
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        async with httpx.AsyncClient(
            transport=self.transport, timeout=self.timeout_seconds
        ) as client:
            response = await client.get(
                f"{self.base_url}/search", params={"q": query, "format": "json", "safesearch": 1}
            )
            response.raise_for_status()
            items = response.json().get("results", [])
        results: list[SearchResult] = []
        for item in items[:max_results]:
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
