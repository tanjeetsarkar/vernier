"""Optional, explicitly selected BYOK adapters for public search and reading."""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING, Literal

import httpx

from omni_bi.net.acquisition import Acquired
from omni_bi.net.egress import EgressError, FetchResult
from omni_bi.net.search import SearchResult

if TYPE_CHECKING:
    from pydantic import SecretStr

    from omni_bi.net.acquisition import AcquisitionPipeline

ReaderName = Literal["jina", "firecrawl"]


class KeyedSearchProvider:
    def __init__(
        self, name: Literal["tavily", "exa"], key: SecretStr, pipeline: AcquisitionPipeline
    ) -> None:
        self.name = name
        self._key = key
        self._pipeline = pipeline

    async def search(self, query: str, max_results: int) -> list[SearchResult]:
        if self.name == "tavily":
            url = "https://api.tavily.com/search"
            headers = {"authorization": f"Bearer {self._key.get_secret_value()}"}
            payload = {"query": query, "max_results": max_results, "include_answer": False}
        else:
            url = "https://api.exa.ai/search"
            headers = {"x-api-key": self._key.get_secret_value()}
            payload = {"query": query, "numResults": max_results, "type": "keyword"}
        result = await self._pipeline.provider_request(url, headers=headers, payload=payload)
        data = _json_object(result)
        items = data.get("results")
        if not isinstance(items, list):
            raise EgressError("invalid search provider response")
        leads: list[SearchResult] = []
        for item in items[:max_results]:
            if not isinstance(item, dict):
                continue
            link = item.get("url")
            if not isinstance(link, str) or not link.startswith(("http://", "https://")):
                continue
            leads.append(
                SearchResult(
                    url=link,
                    title=str(item.get("title") or link)[:200],
                    snippet=str(item.get("content") or "")[:400],
                )
            )
        return leads


async def read_public_page(
    pipeline: AcquisitionPipeline, direct: Acquired, provider: ReaderName, key: SecretStr
) -> Acquired:
    snapshot = direct.snapshot
    url = httpx.URL(snapshot.url)
    headers = snapshot.headers
    cache_control = headers.get("cache-control", "").lower()
    if (
        direct.blocked
        or snapshot.status_code != 200
        or snapshot.redirects
        or url.query
        or url.port is not None
        or "set-cookie" in headers
        or "private" in cache_control
        or "no-store" in cache_control
        or _ip_host(url.host)
    ):
        raise EgressError("this URL is not eligible for third-party reading")
    auth = {"authorization": f"Bearer {key.get_secret_value()}", "accept": "application/json"}
    if provider == "jina":
        fetched = await pipeline.provider_request(
            "https://r.jina.ai/", headers=auth, payload={"url": snapshot.url}
        )
        data = _json_object(fetched).get("data")
        markdown_key = "content"
        source = data.get("url") if isinstance(data, dict) else None
    else:
        fetched = await pipeline.provider_request(
            "https://api.firecrawl.dev/v2/scrape",
            headers=auth,
            payload={
                "url": snapshot.url,
                "formats": ["markdown"],
                "proxy": "basic",
                "onlyMainContent": True,
            },
        )
        data = _json_object(fetched).get("data")
        metadata = data.get("metadata") if isinstance(data, dict) else None
        if not isinstance(metadata, dict) or metadata.get("statusCode") != 200:
            raise EgressError("reader did not report successful public access")
        source = metadata.get("url") or metadata.get("sourceURL")
        markdown_key = "markdown"
    if (
        not isinstance(data, dict)
        or source != snapshot.url
        or not isinstance(text := data.get(markdown_key), str)
    ):
        raise EgressError("reader did not return text for the verified public URL")
    if len(text.strip()) <= len(direct.text):
        raise EgressError("reader did not return additional text")
    return Acquired(
        direct.snapshot, direct.metadata, text.strip(), method="reader", secondary_snapshot=fetched
    )


def _json_object(fetched: FetchResult) -> dict[str, object]:
    try:
        decoded = httpx.Response(200, content=fetched.body).json()
    except ValueError as exc:
        raise EgressError("provider returned invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise EgressError("provider returned an invalid payload")
    return decoded


def _ip_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
