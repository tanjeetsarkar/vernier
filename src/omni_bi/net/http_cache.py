"""SQLite HTTP cache for anonymous, bounded single-hop acquisition requests."""

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import hishel
import httpx

from omni_bi.net.egress import FetchResult


async def _stream(body: bytes) -> AsyncIterator[bytes]:
    yield body


class AcquisitionCache:
    def __init__(
        self, path: Path, send: Callable[[str, dict[str, str]], Awaitable[FetchResult]]
    ) -> None:
        self._storage = hishel.AsyncSqliteStorage(database_path=path, default_ttl=86400)
        self._used = False

        async def sender(request: hishel.Request) -> hishel.Response:
            fetched = await send(request.url, dict(request.headers))
            headers = dict(fetched.headers)
            if fetched.status_code not in {200, 304} or "set-cookie" in headers:
                headers["cache-control"] = "no-store"
            return hishel.Response(
                fetched.status_code, hishel.Headers(headers), _stream(fetched.body)
            )

        self._proxy = hishel.AsyncCacheProxy(sender, storage=self._storage)

    async def fetch(self, url: str, headers: dict[str, str]) -> FetchResult:
        self._used = True
        response = await self._proxy.handle_request(
            hishel.Request("GET", url, hishel.Headers({**headers, "cache-control": "no-cache"}))
        )
        returned_headers = httpx.Headers(dict(response.headers))
        return FetchResult(
            url=url,
            status_code=response.status_code,
            content_type=returned_headers.get("content-type", ""),
            body=await response.aread(),
            headers=returned_headers,
        )

    async def close(self) -> None:
        if self._used:
            await self._storage.close()
