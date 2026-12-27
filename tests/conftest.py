"""Shared offline fixtures: temporary data dir, mock LLM settings, and embedded stores."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from omni_bi.config import Settings
from omni_bi.services import Services, build_services
from omni_bi.store.duckdb_store import DuckDBAnalyticsStore
from omni_bi.store.sqlite_store import SQLiteStore
from tests.helpers import FakeSearch, Route, fake_fetcher

FIXTURES = Path(__file__).parent / "fixtures"
TEST_DIM = 64


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        omni_data_dir=tmp_path / "data",
        llm_provider="mock",
        embedding_dim=TEST_DIM,
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
    )
    s.ensure_dirs()
    return s


@pytest.fixture
async def store(settings: Settings) -> AsyncIterator[SQLiteStore]:
    s = SQLiteStore(settings.sqlite_path, embedding_dim=TEST_DIM)
    yield s
    await s.close()


@pytest.fixture
def analytics(settings: Settings) -> DuckDBAnalyticsStore:
    return DuckDBAnalyticsStore(settings.duckdb_path)


@pytest.fixture
def fake_search() -> FakeSearch:
    return FakeSearch()


@pytest.fixture
def fetch_routes() -> dict[str, Route]:
    """Mutable URL -> (status, headers, body) table served by the offline fetcher."""
    return {}


@pytest.fixture
async def services(
    settings: Settings, fake_search: FakeSearch, fetch_routes: dict[str, Route]
) -> AsyncIterator[Services]:
    svc = await build_services(settings, fetcher=fake_fetcher(fetch_routes), search=fake_search)
    yield svc
    await svc.close()


@pytest.fixture
async def seeded(services: Services) -> Services:
    """Services with the sample sales dataset and sample news feed ingested."""
    await services.ingest("local_dataset", {"path": str(FIXTURES / "sample_sales.csv")})
    await services.ingest("rss_news", {"path": str(FIXTURES / "sample_news.xml")})
    return services
