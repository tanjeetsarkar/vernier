"""Offline doubles: fake DNS + HTTP transport for the egress layer, and a fake search provider."""

from __future__ import annotations

from collections.abc import Callable

import httpx

from omni_bi.net.egress import SafeFetcher
from omni_bi.net.search import SearchResult

Route = tuple[int, dict[str, str], bytes]


def fake_fetcher(
    routes: dict[str, Route], dns: dict[str, str] | None = None, requested: list[str] | None = None
) -> SafeFetcher:
    table = {
        "news.example.com": "93.184.216.34",
        "public.example.org": "93.184.216.35",
        **(dns or {}),
    }

    def resolver(host: str) -> list[str]:
        if host not in table:
            raise OSError("NXDOMAIN")
        return [table[host]]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if requested is not None:
            requested.append(url)
        status, headers, body = routes.get(url, (404, {}, b"not found"))
        return httpx.Response(status, headers=headers, content=body)

    return SafeFetcher(resolver=resolver, transport=httpx.MockTransport(handler))


class FakeSearch:
    name = "fake"

    def __init__(
        self, results: list[SearchResult] | Callable[[str], list[SearchResult]] | None = None
    ) -> None:
        self.queries: list[str] = []
        self._results = results or []

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        self.queries.append(query)
        results = self._results(query) if callable(self._results) else self._results
        return results[:max_results]


def html_page(title: str, body: str) -> bytes:
    paragraphs = "".join(f"<p>{p}</p>" for p in body.split("\n\n"))
    return f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1>{paragraphs}</article></body></html>".encode()
