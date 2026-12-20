"""Composition root: builds stores, LLM client, network clients, and the plugin registry."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from omni_bi.config import Settings
from omni_bi.harness.llm import LLMClient, MockLLMClient, OpenAILLMClient
from omni_bi.models import IngestResponse, WorkspaceStatus
from omni_bi.net.egress import SafeFetcher
from omni_bi.net.search import SearchProvider, SearxngProvider
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.registry import PluginRegistry
from omni_bi.starters import build_digests, enrich_digests
from omni_bi.store.blob_store import LocalBlobStore
from omni_bi.store.duckdb_store import DuckDBAnalyticsStore
from omni_bi.store.sqlite_store import SQLiteStore

log = logging.getLogger(__name__)


class UnknownPluginError(KeyError):
    pass


class PluginInputError(ValueError):
    pass


@dataclass
class WebPolicy:
    """Effective public-web access for runs, with human-readable reasons when disabled."""

    search_effective: bool
    fetch_effective: bool
    reason: str | None = None


@dataclass
class Services:
    settings: Settings
    store: SQLiteStore
    analytics: DuckDBAnalyticsStore
    blobs: LocalBlobStore
    llm: LLMClient
    fetcher: SafeFetcher
    search: SearchProvider | None
    registry: PluginRegistry
    extras: dict[str, Any] = field(default_factory=dict[str, Any])

    def context(self, run_id: str | None = None, *, web: WebPolicy | None = None) -> PluginContext:
        return PluginContext(
            settings=self.settings,
            store=self.store,
            analytics=self.analytics,
            blobs=self.blobs,
            llm=self.llm,
            fetcher=self.fetcher,
            search=self.search,
            run_id=run_id,
            web_enabled=bool(web and web.fetch_effective),
        )

    async def web_policy(self) -> WebPolicy:
        enabled = (await self.store.get_workspace_settings()).web_search_enabled
        if not enabled:
            return WebPolicy(False, False, "public web access is not enabled for this workspace")
        if self.search is None:
            return WebPolicy(False, True, "no public search provider is configured")
        return WebPolicy(True, True)

    async def workspace_status(self) -> WorkspaceStatus:
        ws = await self.store.get_workspace_settings()
        return WorkspaceStatus(
            settings=ws,
            web_search_configured=self.search is not None,
            web_search_provider=self.settings.web_search_provider,
            web_search_effective=ws.web_search_enabled and self.search is not None,
            llm_provider=self.settings.llm_provider,
            llm_model=self.llm.model,
            mcp_enabled=self.settings.mcp_enabled,
        )

    async def ingest(self, plugin_name: str, params: dict[str, Any]) -> IngestResponse:
        plugin = self.registry.ingestors.get(plugin_name)
        if plugin is None:
            raise UnknownPluginError(plugin_name)
        try:
            validated: BaseModel = plugin.InputSchema.model_validate(params)
        except ValidationError as exc:
            raise PluginInputError(str(exc)) from exc
        result = await plugin.ingest(self.context(), validated)
        digests, warnings = await build_digests(
            self.store, self.analytics, result.datasets, result.documents
        )
        if digests and self.settings.omni_auto_digest_llm:
            digests = await enrich_digests(self.llm, digests)
        for digest in digests:
            await self.store.upsert_digest(digest)
        response = IngestResponse(plugin=plugin_name, **result.model_dump(), digests=digests)
        response.warnings.extend(warnings)
        return response

    async def close(self) -> None:
        await self.store.close()
        await self.analytics.close()


def build_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "mock":
        if settings.omni_mock_script:
            return MockLLMClient.from_file(
                settings.omni_mock_script,
                embedding_dim=settings.embedding_dim,
                delay_ms=settings.omni_mock_delay_ms,
            )
        return MockLLMClient(
            embedding_dim=settings.embedding_dim, delay_ms=settings.omni_mock_delay_ms
        )

    base_url = settings.llm_base_url
    api_key = settings.llm_api_key
    expected_embedding_dim = None
    if settings.llm_provider == "openrouter":
        api_key = api_key.strip()
        if api_key in {"", "ollama"}:
            raise ValueError(
                "LLM_PROVIDER=openrouter requires an OpenRouter API key in LLM_API_KEY"
            )
        base_url = "https://openrouter.ai/api/v1"
        expected_embedding_dim = settings.embedding_dim

    return OpenAILLMClient(
        base_url,
        api_key,
        settings.llm_model,
        settings.embedding_model,
        settings.llm_timeout_seconds,
        expected_embedding_dim=expected_embedding_dim,
    )


def build_search(settings: Settings) -> SearchProvider | None:
    if settings.web_search_provider == "searxng" and settings.web_search_url:
        return SearxngProvider(settings.web_search_url, settings.fetch_timeout_seconds)
    return None


async def build_services(
    settings: Settings,
    *,
    llm: LLMClient | None = None,
    fetcher: SafeFetcher | None = None,
    search: SearchProvider | None = None,
    registry: PluginRegistry | None = None,
) -> Services:
    llm = llm or build_llm(settings)
    settings.ensure_dirs()
    registry = registry or PluginRegistry.discover(settings)
    if settings.mcp_enabled:
        from omni_bi.plugins.mcp_adapter import register_mcp_tools

        await register_mcp_tools(registry, settings)
    return Services(
        settings=settings,
        store=SQLiteStore(settings.sqlite_path, embedding_dim=settings.embedding_dim),
        analytics=DuckDBAnalyticsStore(settings.duckdb_path),
        blobs=LocalBlobStore(settings.blob_dir),
        llm=llm,
        fetcher=fetcher
        or SafeFetcher(
            max_bytes=settings.fetch_max_bytes, timeout_seconds=settings.fetch_timeout_seconds
        ),
        search=search if search is not None else build_search(settings),
        registry=registry,
    )
