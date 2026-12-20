"""DuckDB analytics store: dataset registration, profiling, and guarded read-only SQL.

Each operation opens its own connection under a process lock. Writes (registration) use a
read-write connection; queries use ``read_only=True`` with external access disabled, so SQL
cannot touch the filesystem or network even if static validation were bypassed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import json
import re
import threading
from pathlib import Path
from typing import Any

import duckdb

from omni_bi.models import ColumnProfile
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


class DuckDBAnalyticsStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        duckdb.connect(str(path)).close()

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
    ) -> SqlResult:
        statement = validate_readonly_sql(sql)
        return await asyncio.to_thread(
            self._query, statement, row_limit, timeout_seconds, allowed_tables
        )

    async def list_tables(self) -> list[str]:
        return await asyncio.to_thread(self._list_tables)

    def _register(self, path: Path, name: str, fmt: str) -> tuple[int, list[ColumnProfile]]:
        if not _NAME_RE.match(name):
            raise SqlSecurityError(f"invalid table name: {name!r}")
        reader = _READERS.get(fmt)
        if reader is None:
            raise ValueError(f"unsupported dataset format: {fmt}")
        with self._lock:
            con = duckdb.connect(str(self.path))
            try:
                con.execute(
                    f'CREATE OR REPLACE TABLE "{name}" AS SELECT * FROM {reader}(?)', [str(path)]
                )
                return self._profile(con, name)
            finally:
                con.close()

    def _profile(
        self, con: duckdb.DuckDBPyConnection, name: str
    ) -> tuple[int, list[ColumnProfile]]:
        row = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()
        row_count = int(row[0]) if row else 0
        summary = con.execute(f'SUMMARIZE "{name}"')
        cols = [d[0] for d in summary.description or []]
        summary_rows = summary.fetchall()
        samples = con.execute(f'SELECT * FROM "{name}" LIMIT 3')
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

    def _query(
        self,
        statement: str,
        row_limit: int,
        timeout_seconds: float,
        allowed_tables: frozenset[str] | None,
    ) -> SqlResult:
        with self._lock:
            con = duckdb.connect(
                str(self.path),
                read_only=True,
                config={
                    "enable_external_access": False,
                    "autoinstall_known_extensions": False,
                    "autoload_known_extensions": False,
                    "lock_configuration": True,
                },
            )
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

    def _list_tables(self) -> list[str]:
        with self._lock:
            con = duckdb.connect(str(self.path), read_only=True)
            try:
                return [r[0] for r in con.execute("SHOW TABLES").fetchall()]
            finally:
                con.close()


def _validate_project_sql(
    con: duckdb.DuckDBPyConnection, sql: str, allowed_tables: frozenset[str]
) -> None:
    tree = con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()
    if tree is None:
        raise SqlSecurityError("could not validate project datasets")
    ast = json.loads(tree[0])
    if ast.get("error"):
        raise SqlSecurityError("could not validate project datasets")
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
            if node.get("type") == "BASE_TABLE" and (
                node.get("catalog_name") or node.get("schema_name", "").lower() not in {"", "main"}
            ):
                raise SqlSecurityError("only linked project datasets can be queried")
            nodes.extend(node.values())
    if any(
        name.lower() not in allowed_tables for name in con.get_table_names(sql, qualified=False)
    ):
        raise SqlSecurityError("only linked project datasets can be queried")


class ProjectAnalyticsStore:
    """Read from a project's linked datasets without creating copies of its tables."""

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
        return await self._store.execute_readonly_sql(
            sql, row_limit, timeout_seconds, allowed_tables=frozenset(await self.list_tables())
        )

    async def list_tables(self) -> list[str]:
        return [d.name for d in await self._metadata.list_datasets(project_id=self._project_id)]

    async def close(self) -> None:
        await self._store.close()
