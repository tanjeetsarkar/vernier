"""Semantic-layer persistence: metrics, glossary terms, and endorsed queries (unique by name)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from omni_bi.models import SemanticEntry, SemanticKind, utcnow
from omni_bi.project_models import DEFAULT_PROJECT_ID, GLOBAL_PROJECT_ID
from omni_bi.store.base import DuplicateNameError
from omni_bi.store.sqlite_base import SQLiteBase

_EDITABLE = frozenset(
    {"kind", "name", "description", "dataset_name", "sql_expression", "synonyms", "endorsed"}
)


def _entry(row: sqlite3.Row) -> SemanticEntry:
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
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


class SemanticMixin(SQLiteBase):
    async def add_semantic_entry(self, entry: SemanticEntry) -> None:
        def work() -> None:
            try:
                self._conn.execute(
                    "INSERT INTO semantic_entries (id, kind, name, description, dataset_name,"
                    " sql_expression, synonyms_json, endorsed, source_run_id, created_at, updated_at,"
                    " project_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        entry.id,
                        entry.kind,
                        entry.name,
                        entry.description,
                        entry.dataset_name,
                        entry.sql_expression,
                        json.dumps(entry.synonyms),
                        int(entry.endorsed),
                        entry.source_run_id,
                        entry.created_at.isoformat(),
                        entry.updated_at.isoformat(),
                        entry.project_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateNameError(f"semantic entry {entry.name!r} already exists") from exc

        await self._call(work)

    async def get_semantic_entry(self, entry_id: str) -> SemanticEntry | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM semantic_entries WHERE id=?", (entry_id,)
            ).fetchone()
        )
        return _entry(row) if row else None

    async def get_semantic_entry_by_name(
        self, name: str, *, project_id: str = DEFAULT_PROJECT_ID
    ) -> SemanticEntry | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM semantic_entries WHERE name=? AND project_id=?", (name, project_id)
            ).fetchone()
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
        if include_global:
            scope = "(project_id=? OR (project_id=? AND endorsed=1))"
            args: list[Any] = [project_id, GLOBAL_PROJECT_ID]
        else:
            scope = "project_id=?"
            args = [project_id]
        clauses = [scope]
        if kind is not None:
            clauses.append("kind=?")
            args.append(kind)
        if dataset_name is not None:
            clauses.append("dataset_name=?")
            args.append(dataset_name)
        if endorsed_only:
            clauses.append("endorsed=1")
        where = " AND ".join(clauses)
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM semantic_entries WHERE {where} ORDER BY name, id", args
            ).fetchall()
        )
        local_names = {r["name"] for r in rows if r["project_id"] == project_id}
        return [
            _entry(r) for r in rows if r["project_id"] == project_id or r["name"] not in local_names
        ]

    async def update_semantic_entry(self, entry_id: str, **fields: Any) -> SemanticEntry | None:
        unknown = set(fields) - _EDITABLE
        if unknown:
            raise ValueError(f"unknown semantic fields: {sorted(unknown)}")
        columns = {
            ("synonyms_json" if k == "synonyms" else k): (
                json.dumps(v) if k == "synonyms" else int(v) if k == "endorsed" else v
            )
            for k, v in fields.items()
        }
        columns["updated_at"] = utcnow().isoformat()
        assignments = ", ".join(f"{k}=?" for k in columns)

        def work() -> sqlite3.Row | None:
            try:
                self._conn.execute(
                    f"UPDATE semantic_entries SET {assignments} WHERE id=?",
                    (*columns.values(), entry_id),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateNameError(
                    f"semantic entry {fields.get('name')!r} already exists"
                ) from exc
            return self._conn.execute(
                "SELECT * FROM semantic_entries WHERE id=?", (entry_id,)
            ).fetchone()

        row = await self._call(work)
        return _entry(row) if row else None

    async def delete_semantic_entry(self, entry_id: str) -> bool:
        cur = await self._call(
            lambda: self._conn.execute("DELETE FROM semantic_entries WHERE id=?", (entry_id,))
        )
        return cur.rowcount > 0
