"""SSRF-safe HTTP fetching. Every hop (including redirects) must resolve to public addresses.

Known limitation (v1): the hostname is resolved for validation and again by the HTTP client,
so a DNS-rebinding attacker could race the two lookups. Documented in the security model.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import httpx

Resolver = Callable[[str], list[str]]
MAX_REDIRECTS = 5
USER_AGENT = "omni-bi/0.1 (+local-first research assistant)"


class EgressError(ValueError):
    """The destination is not an allowed public HTTP(S) endpoint."""


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    return sorted({str(info[4][0]) for info in infos})


def check_public_ip(raw: str) -> None:
    addr = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if not addr.is_global or addr.is_multicast or addr.is_reserved:
        raise EgressError(f"destination address {addr} is not public")


def validate_public_url(url: str, resolver: Resolver = system_resolver) -> httpx.URL:
    """Reject non-HTTP(S), credentials in URLs, and hosts resolving to non-public addresses."""
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError) as exc:
        raise EgressError(f"invalid URL: {exc}") from exc
    if parsed.scheme not in ("http", "https"):
        raise EgressError("only http and https URLs are allowed")
    if parsed.userinfo:
        raise EgressError("credentials in URLs are not allowed")
    host = parsed.host
    if not host:
        raise EgressError("URL has no host")
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(
        ".localhost"
    ):
        raise EgressError("localhost is not allowed")
    try:
        check_public_ip(host)
        return parsed
    except ValueError as exc:
        if isinstance(exc, EgressError):
            raise
    try:
        addresses = resolver(host)
    except OSError as exc:
        raise EgressError(f"could not resolve {host}") from exc
    if not addresses:
        raise EgressError(f"could not resolve {host}")
    for address in addresses:
        check_public_ip(address)
    return parsed


@dataclass
class FetchResult:
    url: str
    status_code: int
    content_type: str
    body: bytes
    redirects: list[str] = field(default_factory=list)
    headers: httpx.Headers = field(default_factory=httpx.Headers)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class SafeFetcher:
    """GET public URLs with redirect re-validation, a byte cap, and a timeout."""

    def __init__(
        self,
        *,
        max_bytes: int = 2_000_000,
        timeout_seconds: float = 15.0,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.timeout_seconds = timeout_seconds
        self.resolver = resolver
        self.transport = transport

    async def validate(self, url: str) -> httpx.URL:
        return await asyncio.to_thread(validate_public_url, url, self.resolver)

    async def fetch(self, url: str) -> FetchResult:
        redirects: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            result = await self.request_once(current, read_redirect_body=False)
            if target := redirect_url(result):
                current = target
                redirects.append(current)
                continue
            result.redirects = redirects
            return result
        raise EgressError(f"too many redirects (>{MAX_REDIRECTS})")

    async def request_once(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        payload: object = None,
        read_redirect_body: bool = True,
    ) -> FetchResult:
        target = await self.validate(url)
        async with (
            httpx.AsyncClient(
                transport=self.transport,
                timeout=self.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                headers={"User-Agent": USER_AGENT},
            ) as client,
            client.stream(
                "GET" if payload is None else "POST", target, headers=headers, json=payload
            ) as response,
        ):
            body = (
                b""
                if response.has_redirect_location and not read_redirect_body
                else await self._read_capped(response)
            )
            return FetchResult(
                url=str(target),
                status_code=response.status_code,
                content_type=response.headers.get("content-type", ""),
                body=body,
                headers=response.headers,
            )

    async def post_json(self, url: str, payload: object) -> int:
        target = await self.validate(url)
        async with httpx.AsyncClient(
            transport=self.transport, timeout=self.timeout_seconds, follow_redirects=False
        ) as client:
            response = await client.post(target, json=payload, headers={"User-Agent": USER_AGENT})
            return response.status_code

    async def _read_capped(self, response: httpx.Response) -> bytes:
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > self.max_bytes:
                raise EgressError(f"response exceeds {self.max_bytes} bytes")
            chunks.append(chunk)
        return b"".join(chunks)


def redirect_url(result: FetchResult) -> str | None:
    location = result.headers.get("location")
    if result.status_code not in {301, 302, 303, 307, 308} or not location:
        return None
    return str(httpx.URL(result.url).join(location))
