"""Structured metadata and visible article extraction, without following embedded links."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any

import extruct
import trafilatura
from lxml import etree, html
from trafilatura.settings import Document
from trafilatura.xml import xmltotxt

from omni_bi.acquisition_models import BlockReason, FreeMetadata
from omni_bi.net.egress import FetchResult

log = logging.getLogger(__name__)
_LOGIN_PATH = re.compile(r"(?:^|/)(?:log[-_]?in|sign[-_]?in|subscribe|paywall)(?:[./]|$)", re.I)
_SPA_MARKER = re.compile(
    r"""__NEXT_DATA__|data-reactroot|(?:id\s*=\s*['"](?:root|app|__next)['"])""", re.I
)


def response_block(fetched: FetchResult, path: str = "") -> BlockReason | None:
    if fetched.headers.get("cf-mitigated", "").strip().lower() == "challenge":
        return "challenge"
    if is_html(fetched) and b"window._cf_chl_opt" in fetched.body:
        return "challenge"
    if fetched.status_code == 429 or (
        fetched.status_code == 503 and "retry-after" in fetched.headers
    ):
        return "rate_limited"
    if fetched.status_code == 402 or _LOGIN_PATH.search(path):
        return "paywall"
    if fetched.status_code in {401, 403}:
        return "auth_required"
    return None


def is_html(fetched: FetchResult) -> bool:
    return "html" in fetched.content_type.lower() or fetched.body.lstrip()[:16].lower().startswith(
        (b"<!doctype html", b"<html", b"<head")
    )


def is_spa(raw: str) -> bool:
    return "<script" in raw.lower() and bool(_SPA_MARKER.search(raw))


def _objects(value: object) -> Iterator[dict[str, Any]]:
    # Iteration avoids recursion on nested structured data from untrusted pages.
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            yield current
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))


def _scalar(value: object) -> str | None:
    if isinstance(value, str):
        return " ".join(value.split())[:300] or None
    if isinstance(value, dict):
        name = value.get("name")
        return " ".join(name.split())[:300] if isinstance(name, str) else None
    if isinstance(value, list):
        return next(
            (part for item in value if isinstance(item, (str, dict)) and (part := _scalar(item))),
            None,
        )
    return None


def structured_metadata(raw: str, url: str) -> tuple[FreeMetadata, bool]:
    try:
        data = extruct.extract(
            raw, base_url=url, syntaxes=["json-ld", "opengraph", "microdata"], errors="ignore"
        )
    except (ValueError, TypeError, RecursionError, etree.LxmlError) as exc:
        log.info("Unable to parse web page metadata: %s", type(exc).__name__)
        return FreeMetadata(), False
    metadata = FreeMetadata()
    paywall = False
    for item in _objects([data.get("json-ld"), data.get("microdata")]):
        free = item.get("isAccessibleForFree")
        if free is False or (isinstance(free, str) and free.strip().lower() == "false"):
            paywall = True
        metadata.title = metadata.title or _scalar(item.get("headline"))
        metadata.author = metadata.author or _scalar(item.get("author"))
        metadata.published_at = metadata.published_at or _scalar(item.get("datePublished"))
    for graph in data.get("opengraph", []):
        values = dict(graph.get("properties", []))
        metadata.title = metadata.title or _scalar(values.get("og:title"))
        metadata.author = metadata.author or _scalar(values.get("article:author"))
        metadata.published_at = metadata.published_at or _scalar(
            values.get("article:published_time")
        )
    return metadata, paywall


def article_text(raw: str, url: str, metadata: FreeMetadata) -> str:
    doc = trafilatura.bare_extraction(
        raw, url=url, output_format="markdown", include_comments=False, with_metadata=True
    )
    if not raw.strip():
        return ""
    if not metadata.title:
        try:
            root = html.fromstring(raw)
            metadata.title = _scalar(root.findtext(".//title"))
        except etree.ParserError:
            return ""
    if not isinstance(doc, Document):
        return ""
    metadata.title = metadata.title or _scalar(doc.title)
    metadata.author = metadata.author or _scalar(doc.author)
    metadata.published_at = metadata.published_at or _scalar(doc.date)
    return xmltotxt(doc.body, include_formatting=True).strip()
