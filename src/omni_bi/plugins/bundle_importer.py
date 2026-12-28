"""Facade for universal Claude Code & `agentskills.io` bundle importing and remote fetching."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from omni_bi.config import Settings
from omni_bi.net.egress import EgressError, SafeFetcher
from omni_bi.plugins.bundle_archive import (
    build_deterministic_tarball,
    bundle_object_key,
    extract_archive_bytes,
    load_plugin_bundle,
    normalize_rel_path,
    slugify_id,
    store_plugin_bundle,
)
from omni_bi.plugins.bundle_parser import parse_frontmatter, parse_plugin_bundle
from omni_bi.plugins.skill_models import BundleValidationError

_GITHUB_SLUG_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")
_REF_RE = re.compile(r"^[A-Za-z0-9_./-]{1,128}$")

__all__ = [
    "BundleValidationError",
    "build_deterministic_tarball",
    "bundle_object_key",
    "extract_archive_bytes",
    "fetch_remote_bundle",
    "load_plugin_bundle",
    "normalize_rel_path",
    "parse_frontmatter",
    "parse_plugin_bundle",
    "resolve_remote_archive_url",
    "slugify_id",
    "store_plugin_bundle",
]


def resolve_remote_archive_url(url_or_slug: str, ref: str, settings: Settings) -> str:
    """Turn a GitHub slug or HTTPS URL into an allowlisted archive URL without calling `git`."""
    allow_hosts = {h.strip().lower() for h in settings.plugin_github_allowlist.split(",") if h.strip()}
    raw = url_or_slug.strip()
    if not _REF_RE.match(ref) or ".." in ref:
        raise BundleValidationError(f"invalid git ref: {ref!r}")
    slug_match = _GITHUB_SLUG_RE.match(raw)
    if slug_match:
        owner, repo = slug_match.group(1), slug_match.group(2).removesuffix(".git")
        if "github.com" not in allow_hosts:
            raise BundleValidationError("github.com is not in PLUGIN_GITHUB_ALLOWLIST")
        return f"https://github.com/{owner}/{repo}/archive/{ref}.zip"
    parsed = urlsplit(raw)
    if parsed.scheme != "https" or not parsed.hostname:
        raise BundleValidationError("remote plugin URLs must use https://")
    host = parsed.hostname.lower()
    if host not in allow_hosts:
        raise BundleValidationError(f"host {host!r} is not in PLUGIN_GITHUB_ALLOWLIST")
    if parsed.path.endswith((".zip", ".tar.gz", ".tgz")):
        return raw
    if host == "github.com":
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2:
            owner, repo = parts[0], parts[1].removesuffix(".git")
            return f"https://github.com/{owner}/{repo}/archive/{ref}.zip"
    raise BundleValidationError("remote URL must point to a .zip/.tar.gz archive or GitHub repo")


async def fetch_remote_bundle(
    url_or_slug: str, ref: str, settings: Settings, fetcher: SafeFetcher
) -> tuple[bytes, str]:
    archive_url = resolve_remote_archive_url(url_or_slug, ref, settings)
    bounded = SafeFetcher(
        max_bytes=settings.plugin_max_bundle_bytes,
        timeout_seconds=max(settings.fetch_timeout_seconds, 30.0),
        resolver=fetcher.resolver,
        transport=fetcher.transport,
    )
    try:
        res = await bounded.fetch(archive_url)
    except EgressError as exc:
        raise BundleValidationError(f"blocked remote plugin URL: {exc}") from exc
    if res.status_code >= 400:
        raise BundleValidationError(f"failed downloading plugin bundle (HTTP {res.status_code})")
    return res.body, archive_url
