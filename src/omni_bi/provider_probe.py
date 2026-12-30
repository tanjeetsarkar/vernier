"""SSRF-safe connectivity probes and safe projection helpers for admin-managed LLM providers."""

from __future__ import annotations

import asyncio
import ipaddress
import time
from typing import Any

import httpx

from omni_bi.net.egress import EgressError, Resolver, system_resolver, validate_public_url
from omni_bi.redact import redact_text
from omni_bi.security.secrets import SecretsCipher, SecretsError
from vernier_contracts.settings_v2 import LlmProviderPublic, ModelCatalogItem

_DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
}


def _check_not_metadata_or_link_local(raw: str) -> None:
    addr = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        raise EgressError(f"destination address {addr} is forbidden")


def validate_provider_url(
    url: str,
    *,
    allow_private_hosts: bool,
    resolver: Resolver = system_resolver,
) -> httpx.URL:
    """Validate an LLM provider endpoint URL; metadata/link-local IPs are always blocked."""
    if not allow_private_hosts:
        return validate_public_url(url, resolver=resolver)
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
    if host.lower() in {"metadata.google.internal", "metadata.goog"}:
        raise EgressError("cloud metadata host is forbidden")
    try:
        _check_not_metadata_or_link_local(host)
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
        _check_not_metadata_or_link_local(address)
    return parsed


def mask_provider(row: dict[str, Any], cipher: SecretsCipher | None) -> LlmProviderPublic:
    """Convert a DB provider row into a UI-safe public view with key strictly masked."""
    encrypted = row.get("encrypted_api_key")
    has_key = bool(encrypted)
    hint: str | None = None
    if has_key and cipher is not None and cipher.configured:
        try:
            plain = cipher.decrypt_text(str(encrypted))
            hint = f"…{plain[-4:]}" if len(plain) >= 8 else "configured"
        except SecretsError:
            hint = "configured"
    elif has_key:
        hint = "configured"

    models = [
        ModelCatalogItem.model_validate({**m, "provider_id": row["provider_id"]})
        for m in (row.get("models") or [])
    ]
    return LlmProviderPublic(
        provider_id=str(row["provider_id"]),
        display_name=str(row["display_name"]),
        kind=row["kind"],
        base_url=row.get("base_url"),
        has_api_key=has_key,
        api_key_hint=hint,
        models=models,
        enabled=bool(row.get("enabled", True)),
        updated_at=row["updated_at"],
    )


def _probe_target(kind: str, base_url: str | None, api_key: str | None) -> tuple[str, dict[str, str]]:
    resolved_base = (base_url or _DEFAULT_BASE_URLS.get(kind) or "").strip().rstrip("/")
    if not resolved_base:
        raise ValueError(f"base_url is required for provider kind '{kind}'")
    headers: dict[str, str] = {"Accept": "application/json"}
    if kind == "anthropic":
        url = f"{resolved_base}/v1/models" if not resolved_base.endswith("/v1") else f"{resolved_base}/models"
        headers["anthropic-version"] = "2023-06-01"
        if api_key:
            headers["x-api-key"] = api_key
    elif kind == "gemini":
        url = f"{resolved_base}/models"
        if api_key:
            headers["x-goog-api-key"] = api_key
    elif kind == "azure":
        url = resolved_base
        if api_key:
            headers["api-key"] = api_key
    else:
        url = f"{resolved_base}/models"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    return url, headers


async def test_provider_connectivity(
    row: dict[str, Any],
    *,
    cipher: SecretsCipher,
    allow_private_hosts: bool,
    timeout_seconds: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver = system_resolver,
) -> dict[str, Any]:
    """Probe an LLM provider's models endpoint in Core without exposing credentials."""
    api_key: str | None = None
    if row.get("encrypted_api_key"):
        try:
            api_key = cipher.decrypt_text(str(row["encrypted_api_key"]))
        except SecretsError as exc:
            return {"ok": False, "latency_ms": 0, "model_count": 0, "error": str(exc)}

    try:
        url, headers = _probe_target(str(row["kind"]), row.get("base_url"), api_key)
        await asyncio.to_thread(
            validate_provider_url,
            url,
            allow_private_hosts=allow_private_hosts,
            resolver=resolver,
        )
    except (EgressError, ValueError) as exc:
        return {"ok": False, "latency_ms": 0, "model_count": 0, "error": str(exc)}

    started = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=timeout_seconds, follow_redirects=False, transport=transport
        ) as client:
            resp = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "model_count": 0,
            "error": redact_text(f"{type(exc).__name__}: {exc}", 300),
        }

    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code >= 400:
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model_count": 0,
            "error": redact_text(f"HTTP {resp.status_code}: {resp.text[:200]}", 300),
        }

    model_count = 0
    try:
        data = resp.json()
        if isinstance(data, dict):
            items = data.get("data") or data.get("models")
            if isinstance(items, list):
                model_count = len(items)
    except Exception:
        model_count = 0

    return {"ok": True, "latency_ms": latency_ms, "model_count": model_count, "error": None}
