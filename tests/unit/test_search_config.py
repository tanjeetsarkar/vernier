"""Tests for SearXNG provider SSRF boundary and Docker-network opt-in."""

from __future__ import annotations

from pathlib import Path

from omni_bi.config import Settings
from omni_bi.net.acquisition import AcquisitionPipeline
from omni_bi.net.egress import SafeFetcher
from omni_bi.net.search import SearxngProvider
from omni_bi.services import build_search


def _pipeline(tmp_path: Path) -> AcquisitionPipeline:
    return AcquisitionPipeline(
        SafeFetcher(),
        tmp_path / "http_cache.db",
        "omni-bi-test/1.0",
    )


def test_build_search_blocks_non_loopback_searxng_by_default(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        web_search_provider="searxng",
        web_search_url="http://searxng:8080",
        web_search_allow_private_hosts=False,
    )
    provider = build_search(settings, _pipeline(tmp_path))
    assert isinstance(provider, SearxngProvider)
    assert provider.public_get is not None


def test_build_search_allows_docker_searxng_when_opted_in(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path,
        web_search_provider="searxng",
        web_search_url="http://searxng:8080",
        web_search_allow_private_hosts=True,
    )
    provider = build_search(settings, _pipeline(tmp_path))
    assert isinstance(provider, SearxngProvider)
    assert provider.public_get is None
