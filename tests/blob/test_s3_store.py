"""Tests for `S3BlobStore` and sandboxed DuckDB queries over MinIO-backed Silver Parquet."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omni_bi.pipeline.medallion import promote_to_silver
from omni_bi.store.base import SqlSecurityError
from omni_bi.store.duckdb_store import DuckDBAnalyticsStore
from omni_bi.store.s3_blob_store import S3BlobStore, is_s3_uri, parse_s3_uri

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_s3_uri_helpers_reject_traversal() -> None:
    assert is_s3_uri("s3://vernier/silver/ds_1/snp_1.parquet")
    assert not is_s3_uri("/tmp/local.parquet")
    assert parse_s3_uri("s3://vernier/silver/ds_1/snp_1.parquet") == (
        "vernier",
        "silver/ds_1/snp_1.parquet",
    )
    with pytest.raises(ValueError):
        parse_s3_uri("s3://vernier/silver/../../etc/passwd")
    with pytest.raises(ValueError):
        parse_s3_uri("file:///etc/passwd")


async def test_minio_bronze_and_duckdb_silver_cache_isolation(tmp_path: Path) -> None:
    endpoint = os.environ.get("OMNI_TEST_S3_ENDPOINT")
    if not endpoint:
        pytest.skip("OMNI_TEST_S3_ENDPOINT not set")

    access_key = os.environ.get("OMNI_TEST_S3_ACCESS_KEY", "minioadmin")
    secret_key = os.environ.get("OMNI_TEST_S3_SECRET_KEY", "minioadmin")
    bucket = os.environ.get("OMNI_TEST_S3_BUCKET", "vernier-test-phase1")

    s3_a = S3BlobStore(
        bucket=bucket,
        cache_dir=tmp_path / "pod_a_cache",
        endpoint_url=endpoint,
        access_key=access_key,
        secret_key=secret_key,
        use_path_style=True,
        auto_create_bucket=True,
    )
    # Content-addressed Bronze dedupe & path-traversal rejection
    h1 = s3_a.put_bytes(b"hello minio")
    assert s3_a.exists(h1)
    with pytest.raises(ValueError):
        s3_a.path_for("../../etc/passwd")

    # Promote CSV -> Bronze (MinIO) -> Silver Parquet (MinIO)
    promoted = await promote_to_silver(
        source_path=FIXTURES / "sample_sales.csv",
        fmt="csv",
        dataset_id="ds_minio_test",
        source_id="src_minio_test",
        project_id="prj_default",
        blobs=s3_a,
        silver_dir=tmp_path / "pod_a_silver",
    )
    assert promoted.pipeline_run.silver_snapshot_path is not None
    assert promoted.pipeline_run.silver_snapshot_path.startswith(f"s3://{bucket}/silver/")
    assert s3_a.path_for(promoted.bronze_hash).is_file()

    # Simulate a second stateless pod with an EMPTY cache querying the S3 URI via DuckDB
    s3_b = S3BlobStore(
        bucket=bucket,
        cache_dir=tmp_path / "pod_b_cache",
        endpoint_url=endpoint,
        access_key=access_key,
        secret_key=secret_key,
        use_path_style=True,
        auto_create_bucket=False,
    )
    duck_b = DuckDBAnalyticsStore(
        tmp_path / "pod_b.duckdb",
        silver_dir=tmp_path / "pod_b_silver",
        silver_cache_dir=tmp_path / "pod_b_silver_cache",
        s3_store=s3_b,
    )
    res = await duck_b.execute_readonly_sql(
        "SELECT COUNT(*) AS n FROM sales_minio",
        snapshots={"sales_minio": promoted.pipeline_run.silver_snapshot_path},
    )
    assert res.columns == ["n"]
    assert res.rows == [[promoted.row_count]]

    # DuckDB sandbox must still block direct external access / file reads
    with pytest.raises(SqlSecurityError):
        await duck_b.execute_readonly_sql(
            "SELECT * FROM read_csv_auto('/etc/passwd')",
            snapshots={"sales_minio": promoted.pipeline_run.silver_snapshot_path},
        )
