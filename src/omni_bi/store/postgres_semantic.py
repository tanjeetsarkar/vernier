"""PostgreSQL semantic-layer persistence."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from omni_bi.models import SemanticEntry, SemanticKind, utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID, GLOBAL_PROJECT_ID
from omni_bi.store.base import DuplicateNameError
from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt_req, row_count

_EDITABLE = frozenset(
    {"kind", "name", "description", "dataset_name", "sql_expression", "synonyms", "endorsed"}
)


def _entry(row: asyncpg.Record) -> SemanticEntry:
    return SemanticEntry(
        id=row["id"],
        project_id=row["project_id"],
        kind=row["kind"],
        name=row["name"],
        description=row["description"],
        dataset_name=row["dataset_name"],
        sql_expression=row["sql_expression"],
        synonyms=json.loads(row["synonyms_json"]),
        endorsed=bool(row["endorsed"]),
        source_run_id=row["source_run_id"],
        created_at=parse_dt_req(row["created_at"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


class PostgresSemanticMixin(PostgresBase):
    async def add_semantic_entry(self, entry: SemanticEntry) -> None:
        async with self._acquire() as conn:
            try:
                await conn.execute(
                    "INSERT INTO semantic_entries (id, kind, name, description, dataset_name,"
                    " sql_expression, synonyms_json, endorsed, source_run_id, created_at, updated_at,"
                    " project_id) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
                    entry.id,
                    entry.kind,
                    entry.name,
                    entry.description,
                    entry.dataset_name,
                    entry.sql_expression,
                    json.dumps(entry.synonyms),
                    int(entry.endorsed),
                    entry.source_run_id,
                    iso_utc(entry.created_at),
                    iso_utc(entry.updated_at),
                    entry.project_id,
                )
            except asyncpg.UniqueViolationError as exc:
                raise DuplicateNameError(f"semantic entry {entry.name!r} already exists") from exc

    async def get_semantic_entry(self, entry_id: str) -> SemanticEntry | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM semantic_entries WHERE id=$1", entry_id)
        return _entry(row) if row else None

    async def get_semantic_entry_by_name(
        self, name: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SemanticEntry | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM semantic_entries WHERE name=$1 AND project_id=$2",
                name,
                project_id,
            )
        return _entry(row) if row else None

    async def list_semantic_entries(
        self,
        kind: SemanticKind | None = None,
        dataset_name: str | None = None,
        endorsed_only: bool = False,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
        include_global: bool = False,
    ) -> list[SemanticEntry]:
        args: list[Any] = [project_id]
        if include_global:
            args.append(GLOBAL_PROJECT_ID)
            clauses = ["(project_id=$1 OR (project_id=$2 AND endorsed=1))"]
        else:
            clauses = ["project_id=$1"]
        if kind is not None:
            args.append(kind)
            clauses.append(f"kind=${len(args)}")
        if dataset_name is not None:
            args.append(dataset_name)
            clauses.append(f"dataset_name=${len(args)}")
        if endorsed_only:
            clauses.append("endorsed=1")
        where = " AND ".join(clauses)
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM semantic_entries WHERE {where} ORDER BY name, id", *args
            )
        local_names = {r["name"] for r in rows if r["project_id"] == project_id}
        return [
            _entry(r) for r in rows if r["project_id"] == project_id or r["name"] not in local_names
        ]

    async def update_semantic_entry(self, entry_id: str, **fields: Any) -> SemanticEntry | None:
        unknown = set(fields) - _EDITABLE
        if unknown:
            raise ValueError(f"unknown semantic fields: {sorted(unknown)}")
        columns: dict[str, Any] = {
            ("synonyms_json" if k == "synonyms" else k): (
                json.dumps(v) if k == "synonyms" else int(v) if k == "endorsed" else v
            )
            for k, v in fields.items()
        }
        columns["updated_at"] = utcnow().isoformat()
        keys = list(columns.keys())
        assignments = ", ".join(f"{k}=${i + 1}" for i, k in enumerate(keys))
        values = [columns[k] for k in keys]
        async with self._acquire() as conn:
            try:
                row = await conn.fetchrow(
                    f"UPDATE semantic_entries SET {assignments} WHERE id=${len(keys) + 1} RETURNING *",
                    *values,
                    entry_id,
                )
            except asyncpg.UniqueViolationError as exc:
                raise DuplicateNameError(
                    f"semantic entry {fields.get('name')!r} already exists"
                ) from exc
        return _entry(row) if row else None

    async def delete_semantic_entry(self, entry_id: str) -> bool:
        async with self._acquire() as conn:
            tag = await conn.execute("DELETE FROM semantic_entries WHERE id=$1", entry_id)
        return row_count(tag) > 0
