"""DuckDB analytics store: read-only `:memory:` SQL over immutable Silver Parquet snapshots.

Each query opens an isolated in-memory DuckDB connection configured with `memory_limit='1GB'`,
`threads=2`, `allowed_paths=[<exact active Silver Parquet snapshots>]`,
`enable_external_access=false`, and `lock_configuration=true`. Zero DuckDB file locks are held
across queries or processes, so concurrent API queries and worker Parquet writes never contend.

Note: DuckDB 2.0.1 forbids `read_only=True` on `:memory:` connections, so read-only isolation is
enforced via `sql_guard.validate_readonly_sql()`, AST `BASE_TABLE` scoping, `allowed_paths`,
`enable_external_access=false`, and `lock_configuration=true`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

import duckdb

from omni_bi.models import ColumnProfile, new_id
from omni_bi.store.base import (
    MetadataStore,
    SqlQueryError,
    SqlResult,
    SqlSecurityError,
    SqlTimeoutError,
)
from omni_bi.store.sql_guard import validate_readonly_sql

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_READERS = {"csv": "read_csv_auto", "parquet": "read_parquet", "json": "read_json_auto"}
_SCOPED_TABLE_FUNCTIONS = frozenset({"generate_series", "range", "unnest"})
_ALLOWED_SCHEMAS = frozenset({"", "main", "datasets"})
_DEFAULT_MEMORY_LIMIT = "1GB"
_DEFAULT_THREADS = 2


def sanitize_table_name(raw: str) -> str:
    """Map an arbitrary filename/stem to `^[a-z][a-z0-9_]{0,62}$`."""
    name = re.sub(r"[^a-z0-9_]+", "_", raw.lower()).strip("_")
    if not name or not name[0].isalpha():
        name = f"t_{name}"
    return name[:63].rstrip("_") or "t_data"


def _jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def profile_duckdb_relation(
    con: duckdb.DuckDBPyConnection, relation_sql: str
) -> tuple[int, list[ColumnProfile]]:
    """Compute exact row count and per-column summaries for a DuckDB table/view expression."""
    row = con.execute(f"SELECT COUNT(*) FROM {relation_sql}").fetchone()
    row_count = int(row[0]) if row else 0
    summary = con.execute(f"SUMMARIZE SELECT * FROM {relation_sql}")
    cols = [d[0] for d in summary.description or []]
    summary_rows = summary.fetchall()
    samples = con.execute(f"SELECT * FROM {relation_sql} LIMIT 3")
    sample_cols = [d[0] for d in samples.description or []]
    sample_rows = samples.fetchall()
    profiles: list[ColumnProfile] = []
    for raw in summary_rows:
        rec = dict(zip(cols, raw, strict=False))
        col = str(rec["column_name"])
        idx = sample_cols.index(col)
        null_pct = rec.get("null_percentage")
        profiles.append(
            ColumnProfile(
                name=col,
                dtype=str(rec["column_type"]),
                null_pct=float(null_pct) if null_pct is not None else 0.0,
                distinct_count=int(rec.get("approx_unique") or 0),
                min=None if rec.get("min") is None else str(rec["min"]),
                max=None if rec.get("max") is None else str(rec["max"]),
                sample_values=[_jsonable(r[idx]) for r in sample_rows],
            )
        )
    return row_count, profiles


def _sql_quote_literal(value: str) -> str:
    return value.replace("'", "''")


class DuckDBAnalyticsStore:
    """Lock-free SQL query runner over immutable Silver Parquet snapshots (local or S3-cached)."""

    def __init__(
        self,
        path: Path,
        *,
        silver_dir: Path | None = None,
        silver_cache_dir: Path | None = None,
        s3_store: Any | None = None,
        metadata: MetadataStore | None = None,
        memory_limit: str = _DEFAULT_MEMORY_LIMIT,
        threads: int = _DEFAULT_THREADS,
    ) -> None:
        self.path = path
        self.silver_dir = (silver_dir or (path.parent / "silver")).resolve()
        self.silver_dir.mkdir(parents=True, exist_ok=True)
        self.silver_cache_dir = (silver_cache_dir or (path.parent / "silver_cache")).resolve()
        self.silver_cache_dir.mkdir(parents=True, exist_ok=True)
        self._s3_store = s3_store
        self._metadata = metadata
        self.memory_limit = memory_limit
        self.threads = threads
        self._catalog_path = self.silver_dir / "_catalog.json"
        self._catalog_lock = threading.Lock()

    async def close(self) -> None:
        return None

    async def register_file(
        self, path: Path, name: str, fmt: str
    ) -> tuple[int, list[ColumnProfile]]:
        return await asyncio.to_thread(self._register, path, name, fmt)

    async def execute_readonly_sql(
        self,
        sql: str,
        row_limit: int = 500,
        timeout_seconds: float = 10.0,
        *,
        allowed_tables: frozenset[str] | None = None,
        snapshots: dict[str, Path | str] | None = None,
    ) -> SqlResult:
        statement = validate_readonly_sql(sql)
        if snapshots is None:
            snapshots = await self._default_snapshots()
        return await asyncio.to_thread(
            self._query, statement, row_limit, timeout_seconds, allowed_tables, snapshots
        )

    async def list_tables(self) -> list[str]:
        snapshots = await self._default_snapshots()
        return sorted(snapshots)

    async def _default_snapshots(self) -> dict[str, Path | str]:
        if self._metadata is not None:
            datasets = await self._metadata.list_datasets()
            return {
                ds.name: ds.active_snapshot_path
                for ds in datasets
                if ds.active_snapshot_path
            }
        return dict(await asyncio.to_thread(self._load_catalog))

    def _load_catalog(self) -> dict[str, Path]:
        with self._catalog_lock:
            if not self._catalog_path.is_file():
                return {}
            raw: dict[str, str] = json.loads(self._catalog_path.read_text())
        return {name: Path(p) for name, p in raw.items()}

    def _update_catalog(self, name: str, snapshot_path: Path) -> None:
        with self._catalog_lock:
            current: dict[str, str] = {}
            if self._catalog_path.is_file():
                current = json.loads(self._catalog_path.read_text())
            current[name] = str(snapshot_path)
            fd, tmp = tempfile.mkstemp(dir=self.silver_dir, suffix=".json.tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(current, fh, sort_keys=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self._catalog_path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise

    def _safe_snapshot_path(self, raw_path: Path | str) -> Path:
        from omni_bi.store.s3_blob_store import is_s3_uri, parse_s3_uri

        if is_s3_uri(raw_path):
            if self._s3_store is None:
                raise SqlQueryError(f"S3 snapshot requires s3_store configuration: {raw_path}")
            bucket, key = parse_s3_uri(str(raw_path))
            local_target = (self.silver_cache_dir / key).resolve()
            if not local_target.is_relative_to(self.silver_cache_dir):
                raise SqlSecurityError(f"S3 snapshot key escapes cache directory: {raw_path}")
            if local_target.suffix.lower() != ".parquet":
                raise SqlQueryError(f"silver snapshot not Parquet: {raw_path}")
            cached = self._s3_store.get_object_to_path(key, local_target, bucket=bucket)
            if not cached.is_file():
                raise SqlQueryError(f"silver snapshot missing in cache: {raw_path}")
            return cached

        resolved = Path(raw_path).resolve()
        if not resolved.is_relative_to(self.silver_dir):
            raise SqlSecurityError(f"snapshot path escapes silver directory: {raw_path}")
        if resolved.suffix.lower() != ".parquet" or not resolved.is_file():
            raise SqlQueryError(f"silver snapshot missing or not Parquet: {raw_path}")
        return resolved

    def _register(self, path: Path, name: str, fmt: str) -> tuple[int, list[ColumnProfile]]:
        if not _NAME_RE.match(name):
            raise SqlSecurityError(f"invalid table name: {name!r}")
        reader = _READERS.get(fmt)
        if reader is None:
            raise ValueError(f"unsupported dataset format: {fmt}")

        target_dir = self.silver_dir / name
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{new_id('snp')}.parquet"
        fd, tmp_name = tempfile.mkstemp(dir=target_dir, suffix=".parquet.tmp")
        os.close(fd)
        tmp_path = Path(tmp_name)
        con = duckdb.connect(":memory:", config={"memory_limit": self.memory_limit, "threads": self.threads})
        try:
            con.execute(
                f'CREATE TEMP TABLE "{name}" AS SELECT * FROM {reader}(?)', [str(path)]
            )
            row_count, profiles = profile_duckdb_relation(con, f'"{name}"')
            escaped_tmp = _sql_quote_literal(str(tmp_path))
            con.execute(f'COPY "{name}" TO \'{escaped_tmp}\' (FORMAT PARQUET)')
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        finally:
            con.close()

        with tmp_path.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
        self._update_catalog(name, target)
        return row_count, profiles

    def _open_sandboxed(self, snapshots: dict[str, Path]) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(
            ":memory:",
            config={
                "memory_limit": self.memory_limit,
                "threads": self.threads,
            },
        )
        try:
            if snapshots:
                con.execute("SET allowed_paths = ?", [[str(p) for p in snapshots.values()]])
            con.execute("SET enable_external_access = false")
            con.execute("SET autoinstall_known_extensions = false")
            con.execute("SET autoload_known_extensions = false")
            if snapshots:
                con.execute("CREATE SCHEMA datasets")
                for tbl_name, snap_path in snapshots.items():
                    escaped = _sql_quote_literal(str(snap_path))
                    con.execute(
                        f'CREATE OR REPLACE VIEW "{tbl_name}" '
                        f"AS SELECT * FROM read_parquet('{escaped}')"
                    )
                    con.execute(
                        f'CREATE OR REPLACE VIEW datasets."{tbl_name}" '
                        f"AS SELECT * FROM read_parquet('{escaped}')"
                    )
            con.execute("SET lock_configuration = true")
            return con
        except BaseException:
            con.close()
            raise

    def _query(
        self,
        statement: str,
        row_limit: int,
        timeout_seconds: float,
        allowed_tables: frozenset[str] | None,
        raw_snapshots: dict[str, Path | str],
    ) -> SqlResult:
        scoped: dict[str, Path] = {}
        for name, snap_path in raw_snapshots.items():
            if not _NAME_RE.match(name):
                continue
            if allowed_tables is not None and name.lower() not in allowed_tables:
                continue
            scoped[name] = self._safe_snapshot_path(snap_path)

        con = self._open_sandboxed(scoped)
        timer = threading.Timer(timeout_seconds, con.interrupt)
        timer.start()
        try:
            if allowed_tables is not None:
                _validate_project_sql(con, statement, allowed_tables)
            cur = con.execute(f"SELECT * FROM ({statement}) AS _q LIMIT {int(row_limit) + 1}")
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchall()
        except duckdb.InterruptException as exc:
            raise SqlTimeoutError(
                f"query exceeded {timeout_seconds}s and was interrupted"
            ) from exc
        except duckdb.PermissionException as exc:
            raise SqlSecurityError(f"blocked by read-only sandbox: {exc}") from exc
        except duckdb.ConversionException as exc:
            raise SqlQueryError(str(exc).splitlines()[0], kind="conversion") from exc
        except (duckdb.BinderException, duckdb.CatalogException) as exc:
            raise SqlQueryError(str(exc).splitlines()[0], kind="binding") from exc
        except duckdb.ParserException as exc:
            raise SqlQueryError(str(exc).splitlines()[0], kind="syntax") from exc
        except duckdb.Error as exc:
            raise SqlQueryError(str(exc).splitlines()[0]) from exc
        finally:
            timer.cancel()
            con.close()
        truncated = len(rows) > row_limit
        rows = rows[:row_limit]
        return SqlResult(
            columns=columns,
            rows=[[_jsonable(v) for v in r] for r in rows],
            row_count=len(rows),
            truncated=truncated,
        )


def _extract_cte_names(node: Any) -> set[str]:
    names: set[str] = set()
    stack: list[Any] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list):
            stack.extend(cur)
        elif isinstance(cur, dict):
            cte_map = cur.get("cte_map")
            if isinstance(cte_map, dict):
                for entry in cte_map.get("map") or []:
                    if isinstance(entry, dict) and isinstance(entry.get("key"), str):
                        names.add(entry["key"].lower())
            stack.extend(cur.values())
    return names


def _validate_project_sql(
    con: duckdb.DuckDBPyConnection, sql: str, allowed_tables: frozenset[str]
) -> None:
    tree = con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()
    if tree is None:
        raise SqlSecurityError("could not validate project datasets")
    ast = json.loads(tree[0])
    if ast.get("error"):
        raise SqlSecurityError("could not validate project datasets")
    cte_names = _extract_cte_names(ast)
    allowed_refs = allowed_tables | cte_names
    nodes: list[Any] = [ast]
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes.extend(node)
        elif isinstance(node, dict):
            if node.get("type") == "TABLE_FUNCTION" and (
                node["function"]["function_name"].lower() not in _SCOPED_TABLE_FUNCTIONS
            ):
                raise SqlSecurityError("table function not allowed in a project query")
            if node.get("type") == "BASE_TABLE":
                catalog = (node.get("catalog_name") or "").lower()
                schema = (node.get("schema_name") or "").lower()
                table = (node.get("table_name") or "").lower()
                if catalog or schema not in _ALLOWED_SCHEMAS:
                    raise SqlSecurityError("only linked project datasets can be queried")
                if table and table not in allowed_refs:
                    raise SqlSecurityError("only linked project datasets can be queried")
            nodes.extend(node.values())


class ProjectAnalyticsStore:
    """Read from a project's linked immutable Silver Parquet snapshots."""

    def __init__(
        self, store: DuckDBAnalyticsStore, metadata: MetadataStore, project_id: str
    ) -> None:
        self._store = store
        self._metadata = metadata
        self._project_id = project_id

    async def register_file(
        self, path: Path, name: str, fmt: str
    ) -> tuple[int, list[ColumnProfile]]:
        return await self._store.register_file(path, name, fmt)

    async def execute_readonly_sql(
        self, sql: str, row_limit: int = 500, timeout_seconds: float = 10.0
    ) -> SqlResult:
        datasets = await self._metadata.list_datasets(project_id=self._project_id)
        allowed = frozenset(ds.name.lower() for ds in datasets)
        snapshots: dict[str, Path | str] = {
            ds.name: ds.active_snapshot_path
            for ds in datasets
            if ds.active_snapshot_path
        }
        return await self._store.execute_readonly_sql(
            sql,
            row_limit,
            timeout_seconds,
            allowed_tables=allowed,
            snapshots=snapshots,
        )

    async def list_tables(self) -> list[str]:
        return [d.name for d in await self._metadata.list_datasets(project_id=self._project_id)]

    async def close(self) -> None:
        await self._store.close()
