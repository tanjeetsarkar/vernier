"""`dlt_connector`: incremental structured connector staging Parquet into the Medallion pipeline."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import dlt
import httpx
from pydantic import BaseModel, ConfigDict, Field

from omni_bi.models import Dataset, new_id, utcnow
from omni_bi.pipeline.medallion import promote_to_silver, summarize_cursor_state
from omni_bi.pipeline.models import PipelineStage
from omni_bi.plugins.protocols import IngestResult, PluginContext
from omni_bi.store.duckdb_store import sanitize_table_name

SourceType = Literal["rest_api", "sql_database", "filesystem", "github", "stripe"]


class DltConnectorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: SourceType = Field(description="Connector type: rest_api, sql_database, filesystem, github, stripe")
    source_config: dict[str, Any] = Field(default_factory=dict, description="Connector configuration")
    dataset_name: str = Field(min_length=1, max_length=120, description="Target dataset name")
    source_id: str | None = Field(default=None, description="Optional stable source ID for schedule/cursor tracking")
    cursor_state: dict[str, Any] = Field(default_factory=dict, description="Incremental cursor state")
    expected_schema: dict[str, str] | None = Field(default=None, description="Optional column type schema")


def _extract_items(payload: Any, data_path: str | None) -> list[dict[str, Any]]:
    node = payload
    if data_path:
        for segment in data_path.split("."):
            if isinstance(node, dict) and segment in node:
                node = node[segment]
            else:
                return []
    if isinstance(node, list):
        return [item if isinstance(item, dict) else {"value": item} for item in node]
    if isinstance(node, dict):
        return [node]
    return []


def _preset_config(source_type: str, source_config: dict[str, Any]) -> dict[str, Any]:
    if source_type == "github":
        repo = source_config.get("repo", "")
        resource = source_config.get("resource", "issues")
        return {
            **source_config,
            "url": source_config.get("url") or f"https://api.github.com/repos/{repo}/{resource}",
            "cursor_field": source_config.get("cursor_field", "updated_at"),
            "headers": {
                "Accept": "application/vnd.github+json",
                **(source_config.get("headers") or {}),
            },
        }
    if source_type == "stripe":
        resource = source_config.get("resource", "charges")
        return {
            **source_config,
            "url": source_config.get("url") or f"https://api.stripe.com/v1/{resource}",
            "data_path": source_config.get("data_path", "data"),
            "cursor_field": source_config.get("cursor_field", "created"),
        }
    return source_config


class DltConnectorIngestor:
    name = "dlt_connector"
    description = "Sync structured API, filesystem, or SQL sources incrementally via dlt into Medallion Parquet."
    InputSchema = DltConnectorInput
    supported_sources = ("rest_api", "sql_database", "filesystem", "github", "stripe")

    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        self._http_client = http_client

    def _build_resource(
        self,
        source_type: str,
        source_config: dict[str, Any],
        cursor_state: dict[str, Any],
    ) -> Any:
        if source_type in {"rest_api", "github", "stripe"}:
            cfg = _preset_config(source_type, source_config)
            url = str(cfg.get("url") or "").strip()
            if not url:
                raise ValueError(f"{source_type} source requires source_config['url']")
            data_path = cfg.get("data_path")
            headers = dict(cfg.get("headers") or {})
            base_params = dict(cfg.get("params") or {})
            cursor_field = cfg.get("cursor_field")
            cursor_value = cursor_state.get(cursor_field) if cursor_field else None
            next_page_key = cfg.get("next_page_key")
            max_pages = int(cfg.get("max_pages", 10))
            client = self._http_client

            @dlt.resource(name=sanitize_table_name(str(cfg.get("resource_name", source_type))))
            def _rest_items() -> Iterator[dict[str, Any]]:
                next_url: str | None = url
                params = dict(base_params)
                if cursor_field and cursor_value is not None:
                    params[str(cfg.get("cursor_param", cursor_field))] = cursor_value
                pages = 0
                own_client = client is None
                sess = client if client is not None else httpx.Client(timeout=30.0)
                try:
                    while next_url and pages < max_pages:
                        resp = sess.get(next_url, headers=headers, params=params if pages == 0 else None)
                        resp.raise_for_status()
                        payload = resp.json()
                        items = _extract_items(payload, str(data_path) if data_path else None)
                        for item in items:
                            yield item
                            if cursor_field and cursor_field in item:
                                val = item[cursor_field]
                                if val is not None and (
                                    cursor_state.get(cursor_field) is None
                                    or str(val) > str(cursor_state[cursor_field])
                                ):
                                    cursor_state[cursor_field] = val
                        pages += 1
                        if next_page_key and isinstance(payload, dict):
                            candidate = payload.get(str(next_page_key))
                            next_url = str(candidate) if candidate else None
                        else:
                            next_url = None
                finally:
                    if own_client:
                        sess.close()

            return _rest_items()

        if source_type == "filesystem":
            raw_path = source_config.get("path")
            if not raw_path:
                raise ValueError("filesystem source requires source_config['path']")
            target = Path(str(raw_path))
            if not target.exists():
                raise ValueError(f"filesystem path not found: {target}")
            fmt = str(source_config.get("format", target.suffix.lstrip(".").lower() or "json"))

            @dlt.resource(name=sanitize_table_name(target.stem))
            def _fs_items() -> Iterator[dict[str, Any]]:
                files = sorted(target.glob(str(source_config.get("glob", "*")))) if target.is_dir() else [target]
                for file_path in files:
                    if not file_path.is_file():
                        continue
                    if fmt in {"json", "jsonl", "ndjson"}:
                        text = file_path.read_text(encoding="utf-8").strip()
                        if not text:
                            continue
                        if file_path.suffix.lower() in {".jsonl", ".ndjson"}:
                            for line in text.splitlines():
                                if line.strip():
                                    yield json.loads(line)
                        else:
                            parsed = json.loads(text)
                            rows = parsed if isinstance(parsed, list) else [parsed]
                            for row in rows:
                                yield row if isinstance(row, dict) else {"value": row}
                    elif fmt == "csv":
                        import csv

                        with file_path.open("r", encoding="utf-8", newline="") as fh:
                            for row in csv.DictReader(fh):
                                yield dict(row)
                    else:
                        raise ValueError(f"unsupported filesystem format for dlt_connector: {fmt}")

            return _fs_items()

        if source_type == "sql_database":
            conn_str = str(source_config.get("connection_url") or "").strip()
            table = str(source_config.get("table") or "").strip()
            if not conn_str or not table:
                raise ValueError("sql_database requires source_config['connection_url'] and ['table']")
            from dlt.sources.sql_database import sql_table  # type: ignore[import-untyped]

            cursor_field = source_config.get("cursor_field")
            incremental = (
                dlt.sources.incremental(cursor_field, initial_value=cursor_state.get(cursor_field))
                if cursor_field
                else None
            )
            return sql_table(credentials=conn_str, table=table, incremental=incremental)

        raise ValueError(f"unsupported source_type: {source_type}")

    def run_sync(
        self,
        *,
        source_type: str,
        source_config: dict[str, Any],
        dataset_name: str,
        staging_dir: Path,
        cursor_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an incremental dlt pipeline writing Parquet files into `staging_dir`."""
        staging_dir.mkdir(parents=True, exist_ok=True)
        state = dict(cursor_state or {})
        safe_name = sanitize_table_name(dataset_name)
        pipeline_dir = staging_dir / "_dlt_state"
        pipeline_dir.mkdir(parents=True, exist_ok=True)
        pipeline = dlt.pipeline(
            pipeline_name=f"vernier_{safe_name}",
            pipelines_dir=str(pipeline_dir),
            destination=dlt.destinations.filesystem(bucket_url=str(staging_dir / "out")),
            dataset_name=safe_name,
        )
        resource = self._build_resource(source_type, source_config, state)
        load_info = pipeline.run(resource, loader_file_format="parquet")
        load_info.raise_on_failed_jobs()
        parquet_files = sorted(str(p) for p in (staging_dir / "out").rglob("*.parquet"))
        return {
            "load_id": load_info.loads_ids[-1] if load_info.loads_ids else None,
            "parquet_files": parquet_files,
            "schema_hash": pipeline.default_schema.version_hash,
            "cursor_state": state,
        }

    async def ingest(self, ctx: PluginContext, params: DltConnectorInput) -> IngestResult:
        if params.source_type in {"rest_api", "github", "stripe"} and self._http_client is None:
            cfg = _preset_config(params.source_type, params.source_config)
            url = str(cfg.get("url") or "").strip()
            if url:
                await ctx.fetcher.validate(url)

        schedule = (
            await ctx.store.get_sync_schedule_by_source(ctx.project_id, params.source_id)
            if params.source_id
            else None
        )
        cursor_state = (
            params.cursor_state
            or (summarize_cursor_state(schedule.cursor_state_json) if schedule else {})
        )
        staging_dir = ctx.settings.omni_data_dir / "staging" / new_id("stg")
        try:
            sync_info = await asyncio.to_thread(
                self.run_sync,
                source_type=params.source_type,
                source_config=params.source_config,
                dataset_name=params.dataset_name,
                staging_dir=staging_dir,
                cursor_state=cursor_state,
            )
            parquet_files = [Path(p) for p in sync_info["parquet_files"]]
            if not parquet_files:
                return IngestResult(warnings=[f"dlt_connector produced no Parquet files for {params.dataset_name}"])

            table_name = sanitize_table_name(params.dataset_name)
            existing = await ctx.store.get_dataset_by_name(table_name)
            ds_id = existing.id if existing else new_id("ds")
            semantic_entries = await ctx.store.list_semantic_entries(
                dataset_name=table_name,
                project_id=ctx.project_id,
                include_global=ctx.include_global_knowledge,
            )
            datasets: list[Dataset] = []
            warnings: list[str] = []
            for pq_file in parquet_files:
                promoted = await promote_to_silver(
                    source_path=pq_file,
                    fmt="parquet",
                    dataset_id=ds_id,
                    source_id=params.source_id or ds_id,
                    project_id=ctx.project_id,
                    blobs=ctx.blobs,
                    silver_dir=ctx.settings.silver_dir,
                    store=ctx.store,
                    idempotency_key=(
                        f"{params.source_id or ds_id}:{sync_info['load_id']}:{pq_file.name}:{sync_info['schema_hash']}"
                    ),
                    schema_version=str(sync_info["schema_hash"]),
                    expected_schema=params.expected_schema,
                    prior_columns=existing.columns if existing else None,
                    semantic_entries=semantic_entries,
                )
                if promoted.pipeline_run.stage == PipelineStage.FAILED or promoted.silver_snapshot_path is None:
                    raise ValueError(
                        promoted.pipeline_run.error_message or f"pipeline validation failed for {params.dataset_name}"
                    )
                if promoted.pipeline_run.stage == PipelineStage.DEGRADED:
                    warnings.append(
                        f"pipeline run {promoted.pipeline_run.run_id} degraded: "
                        f"{promoted.pipeline_run.rows_quarantined} row(s) quarantined to DLQ"
                    )
                if existing is not None:
                    updated = await ctx.store.update_dataset_snapshot(
                        existing.id,
                        active_snapshot_path=(
                            promoted.pipeline_run.silver_snapshot_path
                            or str(promoted.silver_snapshot_path)
                        ),
                        blob_hash=promoted.bronze_hash,
                        row_count=promoted.row_count,
                        columns=promoted.columns,
                        metadata={
                            "format": "parquet",
                            "dlt_load_id": sync_info["load_id"],
                            "schema_hash": sync_info["schema_hash"],
                            "pipeline_run_id": promoted.pipeline_run.run_id,
                        },
                    )
                    if updated is not None:
                        existing = updated
                        datasets = [updated]
                else:
                    dataset = Dataset(
                        id=ds_id,
                        name=table_name,
                        source_plugin=self.name,
                        source_uri=str(params.source_config.get("url") or params.source_config.get("path") or params.source_type),
                        blob_hash=promoted.bronze_hash,
                        row_count=promoted.row_count,
                        columns=promoted.columns,
                        ingested_at=utcnow(),
                        active_snapshot_path=(
                            promoted.pipeline_run.silver_snapshot_path
                            or str(promoted.silver_snapshot_path)
                        ),
                        metadata={
                            "format": "parquet",
                            "dlt_load_id": sync_info["load_id"],
                            "schema_hash": sync_info["schema_hash"],
                            "pipeline_run_id": promoted.pipeline_run.run_id,
                        },
                    )
                    await ctx.store.add_dataset(dataset, project_id=ctx.project_id)
                    existing = dataset
                    datasets = [dataset]

            if schedule is not None:
                await ctx.store.update_sync_schedule_cursor(
                    schedule.schedule_id,
                    json.dumps(sync_info["cursor_state"], sort_keys=True, default=str),
                    last_run_at=utcnow(),
                )
            return IngestResult(datasets=datasets, warnings=warnings)
        finally:
            await asyncio.to_thread(shutil.rmtree, staging_dir, True)


PLUGINS = [DltConnectorIngestor()]
