from __future__ import annotations

import csv

import pytest

from omni_bi.store.base import SqlQueryError, SqlSecurityError, SqlTimeoutError
from omni_bi.store.duckdb_store import DuckDBAnalyticsStore, sanitize_table_name
from tests.conftest import FIXTURES


@pytest.fixture
async def sales(analytics: DuckDBAnalyticsStore) -> DuckDBAnalyticsStore:
    await analytics.register_file(FIXTURES / "sample_sales.csv", "sample_sales", "csv")
    return analytics


async def test_register_profiles_columns(analytics: DuckDBAnalyticsStore) -> None:
    rows, cols = await analytics.register_file(FIXTURES / "sample_sales.csv", "sample_sales", "csv")
    assert rows == 96
    by_name = {c.name: c for c in cols}
    assert by_name["region"].distinct_count >= 4
    assert by_name["revenue"].dtype == "DOUBLE"
    assert len(by_name["month"].sample_values) == 3


async def test_aggregation_is_correct(sales: DuckDBAnalyticsStore) -> None:
    with (FIXTURES / "sample_sales.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    expected = {
        q: round(
            sum(
                float(r["revenue"])
                for r in rows
                if r["region"] == "Northeast" and r["month"][5:7] in months
            )
        )
        for q, months in {"Q2": ("04", "05", "06"), "Q3": ("07", "08", "09")}.items()
    }
    result = await sales.execute_readonly_sql(
        "SELECT 'Q' || quarter(month) AS q, ROUND(SUM(revenue)) AS revenue FROM sample_sales "
        "WHERE region = 'Northeast' AND quarter(month) IN (2, 3) GROUP BY 1 ORDER BY 1"
    )
    assert result.columns == ["q", "revenue"]
    assert {q: v for q, v in result.rows} == expected
    assert expected["Q3"] < expected["Q2"]


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE sample_sales",
        "COPY sample_sales TO '/tmp/out.csv'",
        "SELECT 1; DROP TABLE sample_sales",
        "INSTALL httpfs",
        "ATTACH '/tmp/x.db' AS x",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM '/etc/passwd'",
        "CREATE TABLE t AS SELECT 1",
        "PRAGMA database_list",
    ],
)
async def test_writes_and_external_reads_are_rejected(
    sales: DuckDBAnalyticsStore, sql: str
) -> None:
    with pytest.raises(SqlSecurityError):
        await sales.execute_readonly_sql(sql)
    assert (await sales.execute_readonly_sql("SELECT COUNT(*) FROM sample_sales")).rows == [[96]]


async def test_row_cap_applies_even_with_explicit_limit(sales: DuckDBAnalyticsStore) -> None:
    result = await sales.execute_readonly_sql("SELECT * FROM sample_sales LIMIT 90", row_limit=10)
    assert result.row_count == 10 and result.truncated


async def test_timeout_interrupts_long_query(sales: DuckDBAnalyticsStore) -> None:
    with pytest.raises(SqlTimeoutError):
        await sales.execute_readonly_sql(
            "SELECT COUNT(*) FROM range(100000000) a, range(100000) b", timeout_seconds=0.2
        )


async def test_tables_persist_after_reopen(sales: DuckDBAnalyticsStore) -> None:
    reopened = DuckDBAnalyticsStore(sales.path)
    assert "sample_sales" in await reopened.list_tables()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Sample Sales.csv", "sample_sales_csv"), ("2024-data", "t_2024_data"), ("", "t")],
)
def test_sanitize_table_name(raw: str, expected: str) -> None:
    assert sanitize_table_name(raw) == expected


async def test_quoted_identifiers_are_allowed(sales: DuckDBAnalyticsStore) -> None:
    result = await sales.execute_readonly_sql('SELECT COUNT(*) AS n FROM "sample_sales"')
    assert result.rows == [[96]]


async def test_unknown_table_is_a_query_error(sales: DuckDBAnalyticsStore) -> None:
    with pytest.raises(SqlQueryError):
        await sales.execute_readonly_sql("SELECT * FROM missing_table")
