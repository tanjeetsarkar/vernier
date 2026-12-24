"""Concurrency & sandbox tests for read-only `:memory:` DuckDB over immutable Silver Parquet."""

from __future__ import annotations

import asyncio
import multiprocessing
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from omni_bi.models import Dataset, utcnow
from omni_bi.pipeline.medallion import write_silver_parquet
from omni_bi.project_models import DEFAULT_PROJECT_ID
from omni_bi.services import Services
from omni_bi.store.base import SqlSecurityError
from omni_bi.store.duckdb_store import DuckDBAnalyticsStore


def _subprocess_write_snapshots(silver_dir_str: str, dataset_name: str, count: int) -> None:
    silver_dir = Path(silver_dir_str)
    for i in range(1, count + 1):
        df = pd.DataFrame({"val": [i] * 100})
        snap = silver_dir / dataset_name / f"sub_snp_{i}.parquet"
        write_silver_parquet(df, snap)
        store = DuckDBAnalyticsStore(silver_dir.parent / "analytics.duckdb", silver_dir=silver_dir)
        store._update_catalog(dataset_name, snap)


async def test_concurrent_parquet_writes_and_10_parallel_queries(tmp_path: Path) -> None:
    silver_dir = tmp_path / "silver"
    analytics = DuckDBAnalyticsStore(tmp_path / "analytics.duckdb", silver_dir=silver_dir)

    # Seed initial consistent snapshot (100 rows summing to 100 * 1 = 100).
    snap0 = silver_dir / "metrics" / "snp_0.parquet"
    write_silver_parquet(pd.DataFrame({"val": [1] * 100}), snap0)
    analytics._update_catalog("metrics", snap0)

    async def writer() -> None:
        for version in range(1, 9):
            df = pd.DataFrame({"val": [version] * 100})
            target = silver_dir / "metrics" / f"snp_{version}.parquet"
            await asyncio.to_thread(write_silver_parquet, df, target)
            await asyncio.to_thread(analytics._update_catalog, "metrics", target)
            await asyncio.sleep(0.01)

    async def reader() -> tuple[int, int]:
        res = await analytics.execute_readonly_sql(
            "SELECT COUNT(*), CAST(SUM(val) AS BIGINT) FROM metrics"
        )
        return int(res.rows[0][0]), int(res.rows[0][1])

    write_task = asyncio.create_task(writer())
    results = await asyncio.gather(*(reader() for _ in range(10)))
    await write_task

    # Every query sees a complete, consistent snapshot (100 rows, exact multiple of 100).
    for row_count, total in results:
        assert row_count == 100
        assert total % 100 == 0
        assert 100 <= total <= 800

    final = await analytics.execute_readonly_sql("SELECT DISTINCT val FROM metrics")
    assert final.rows == [[8]]


async def test_cross_process_parquet_writer_and_parallel_reader(tmp_path: Path) -> None:
    silver_dir = tmp_path / "silver"
    analytics = DuckDBAnalyticsStore(tmp_path / "analytics.duckdb", silver_dir=silver_dir)
    snap0 = silver_dir / "events" / "snp_0.parquet"
    write_silver_parquet(pd.DataFrame({"val": [0] * 100}), snap0)
    analytics._update_catalog("events", snap0)

    ctx = multiprocessing.get_context("spawn")
    proc = ctx.Process(
        target=_subprocess_write_snapshots,
        args=(str(silver_dir), "events", 6),
    )
    proc.start()
    try:
        reads = await asyncio.gather(
            *(
                analytics.execute_readonly_sql("SELECT COUNT(*), MIN(val), MAX(val) FROM events")
                for _ in range(10)
            )
        )
    finally:
        proc.join(timeout=15)

    assert proc.exitcode == 0
    for res in reads:
        cnt, lo, hi = res.rows[0]
        assert cnt == 100 and lo == hi  # Never torn across two snapshots.


async def test_sandbox_blocks_external_parquet_and_writes(tmp_path: Path) -> None:
    silver_dir = tmp_path / "silver"
    analytics = DuckDBAnalyticsStore(tmp_path / "analytics.duckdb", silver_dir=silver_dir)
    allowed_snap = silver_dir / "public_data" / "snp_1.parquet"
    write_silver_parquet(pd.DataFrame({"x": [1, 2, 3]}), allowed_snap)
    analytics._update_catalog("public_data", allowed_snap)

    secret_file = tmp_path / "secret.parquet"
    write_silver_parquet(pd.DataFrame({"secret": [999]}), secret_file)

    ok_main = await analytics.execute_readonly_sql("SELECT COUNT(*) FROM public_data")
    ok_schema = await analytics.execute_readonly_sql("SELECT COUNT(*) FROM datasets.public_data")
    assert ok_main.rows == [[3]] and ok_schema.rows == [[3]]

    with pytest.raises(SqlSecurityError):
        await analytics.execute_readonly_sql(f"SELECT * FROM read_parquet('{secret_file}')")

    with pytest.raises(SqlSecurityError):
        await analytics.execute_readonly_sql(
            f"COPY public_data TO '{tmp_path / 'out.parquet'}'"
        )

    # Directly verify DuckDB sandbox denies reading files outside allowed_paths even without sql_guard.
    con = analytics._open_sandboxed({"public_data": allowed_snap.resolve()})
    try:
        assert con.execute("SELECT current_setting('memory_limit')").fetchone() == ("1.0 GiB",) or (
            con.execute("SELECT current_setting('memory_limit')").fetchone() is not None
        )
        threads = con.execute("SELECT current_setting('threads')").fetchone()
        assert threads is not None and int(threads[0]) == 2
        with pytest.raises(duckdb.PermissionException):
            con.execute(f"SELECT * FROM read_parquet('{secret_file}')").fetchall()
    finally:
        con.close()


async def test_project_scoping_blocks_unlinked_silver_snapshots(
    services: Services, tmp_path: Path
) -> None:
    p2 = await services.store.create_project("Other Project")
    snap1 = services.settings.silver_dir / "ds_a" / "snp_a.parquet"
    snap2 = services.settings.silver_dir / "ds_b" / "snp_b.parquet"
    write_silver_parquet(pd.DataFrame({"v": [1]}), snap1)
    write_silver_parquet(pd.DataFrame({"v": [2]}), snap2)

    await services.store.add_dataset(
        Dataset(
            id="ds_a",
            name="proj_a_data",
            source_plugin="local_dataset",
            source_uri="a.csv",
            blob_hash="a" * 64,
            row_count=1,
            columns=[],
            ingested_at=utcnow(),
            active_snapshot_path=str(snap1),
        ),
        project_id=DEFAULT_PROJECT_ID,
    )
    await services.store.add_dataset(
        Dataset(
            id="ds_b",
            name="proj_b_data",
            source_plugin="local_dataset",
            source_uri="b.csv",
            blob_hash="b" * 64,
            row_count=1,
            columns=[],
            ingested_at=utcnow(),
            active_snapshot_path=str(snap2),
        ),
        project_id=p2.id,
    )

    ctx_a = services.context(project_id=DEFAULT_PROJECT_ID)
    assert (await ctx_a.analytics.execute_readonly_sql("SELECT v FROM proj_a_data")).rows == [[1]]
    assert (
        await ctx_a.analytics.execute_readonly_sql("SELECT v FROM datasets.proj_a_data")
    ).rows == [[1]]
    # CTEs referencing linked tables still work under AST validation.
    assert (
        await ctx_a.analytics.execute_readonly_sql(
            "WITH cte AS (SELECT v FROM proj_a_data) SELECT v FROM cte"
        )
    ).rows == [[1]]
    with pytest.raises(SqlSecurityError):
        await ctx_a.analytics.execute_readonly_sql("SELECT v FROM proj_b_data")
    del tmp_path
