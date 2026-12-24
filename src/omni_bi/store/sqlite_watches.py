"""SQLite persistence for recurring `watches` (table created by Alembic `0002`)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.watch_models import Watch

WATCHES_DDL = """
CREATE TABLE IF NOT EXISTS watches (
    watch_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    semantic_entry_id TEXT,
    decision_id TEXT,
    source_id TEXT,
    cron_expr TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TEXT,
    next_run_at TEXT,
    last_status TEXT,
    last_result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_watches_project_enabled ON watches(project_id, enabled);
"""

_EDITABLE = frozenset(
    {
        "name",
        "cron_expr",
        "enabled",
        "decision_id",
        "source_id",
        "last_run_at",
        "next_run_at",
        "last_status",
        "last_result",
        "updated_at",
    }
)


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).isoformat() if dt is not None else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


def _row_to_watch(row: sqlite3.Row) -> Watch:
    return Watch(
        watch_id=str(row["watch_id"]),
        project_id=str(row["project_id"]),
        name=str(row["name"]),
        semantic_entry_id=str(row["semantic_entry_id"]) if row["semantic_entry_id"] is not None else None,
        decision_id=str(row["decision_id"]) if row["decision_id"] is not None else None,
        source_id=str(row["source_id"]) if row["source_id"] is not None else None,
        cron_expr=str(row["cron_expr"]),
        enabled=bool(row["enabled"]),
        last_run_at=_dt(str(row["last_run_at"]) if row["last_run_at"] is not None else None),
        next_run_at=_dt(str(row["next_run_at"]) if row["next_run_at"] is not None else None),
        last_status=str(row["last_status"]) if row["last_status"] is not None else None,
        last_result=json.loads(str(row["last_result_json"] or "{}")),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


class WatchesMixin(SQLiteBase):
    """CRUD and due-watch queries for recurring metric/query watches."""

    def _init_schema(self) -> None:
        super()._init_schema()
        with self._lock:
            self._conn.executescript(WATCHES_DDL)

    async def create_watch(self, watch: Watch) -> Watch:
        await self._call(
            lambda: self._conn.execute(
                """INSERT INTO watches (
                    watch_id, project_id, name, semantic_entry_id, decision_id, source_id,
                    cron_expr, enabled, last_run_at, next_run_at, last_status,
                    last_result_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    watch.watch_id,
                    watch.project_id,
                    watch.name,
                    watch.semantic_entry_id,
                    watch.decision_id,
                    watch.source_id,
                    watch.cron_expr,
                    int(watch.enabled),
                    _iso(watch.last_run_at),
                    _iso(watch.next_run_at),
                    watch.last_status,
                    json.dumps(watch.last_result),
                    _iso(watch.created_at),
                    _iso(watch.updated_at),
                ),
            )
        )
        return watch

    async def get_watch(self, watch_id: str) -> Watch | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM watches WHERE watch_id=?", (watch_id,)
            ).fetchone()
        )
        return _row_to_watch(row) if row is not None else None

    async def list_watches(
        self,
        *,
        project_id: str | None = None,
        source_id: str | None = None,
        decision_id: str | None = None,
        enabled_only: bool = False,
    ) -> list[Watch]:
        clauses: list[str] = []
        args: list[Any] = []
        if project_id is not None:
            clauses.append("project_id=?")
            args.append(project_id)
        if source_id is not None:
            clauses.append("source_id=?")
            args.append(source_id)
        if decision_id is not None:
            clauses.append("decision_id=?")
            args.append(decision_id)
        if enabled_only:
            clauses.append("enabled=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM watches {where} ORDER BY created_at DESC, watch_id DESC",
                args,
            ).fetchall()
        )
        return [_row_to_watch(r) for r in rows]

    async def list_due_watches(self, now: datetime) -> list[Watch]:
        cutoff = _iso(now)
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM watches WHERE enabled=1 AND next_run_at IS NOT NULL "
                "AND next_run_at <= ? ORDER BY next_run_at ASC",
                (cutoff,),
            ).fetchall()
        )
        return [_row_to_watch(r) for r in rows]

    async def update_watch(self, watch_id: str, **fields: Any) -> Watch | None:
        unknown = set(fields) - _EDITABLE
        if unknown:
            raise ValueError(f"unknown watch fields: {sorted(unknown)}")
        if not fields:
            return await self.get_watch(watch_id)
        cols: dict[str, Any] = {}
        for k, v in fields.items():
            if k == "enabled":
                cols["enabled"] = int(bool(v))
            elif k in {"last_run_at", "next_run_at", "updated_at"}:
                cols[k] = _iso(v)
            elif k == "last_result":
                cols["last_result_json"] = json.dumps(v)
            else:
                cols[k] = v
        assignments = ", ".join(f"{c}=?" for c in cols)

        def work(conn: sqlite3.Connection) -> sqlite3.Row | None:
            cur = conn.execute(
                f"UPDATE watches SET {assignments} WHERE watch_id=?",
                (*cols.values(), watch_id),
            )
            if cur.rowcount != 1:
                return None
            return conn.execute("SELECT * FROM watches WHERE watch_id=?", (watch_id,)).fetchone()

        row = await self._call_tx(work)
        return _row_to_watch(row) if row is not None else None

    async def delete_watch(self, watch_id: str) -> bool:
        cur = await self._call(
            lambda: self._conn.execute("DELETE FROM watches WHERE watch_id=?", (watch_id,))
        )
        return cur.rowcount == 1
