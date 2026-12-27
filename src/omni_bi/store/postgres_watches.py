"""PostgreSQL persistence for recurring `watches`."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import asyncpg

from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt, parse_dt_req, row_count
from omni_bi.watch_models import Watch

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


def _row_to_watch(row: asyncpg.Record) -> Watch:
    return Watch(
        watch_id=str(row["watch_id"]),
        project_id=str(row["project_id"]),
        name=str(row["name"]),
        semantic_entry_id=(
            str(row["semantic_entry_id"]) if row["semantic_entry_id"] is not None else None
        ),
        decision_id=str(row["decision_id"]) if row["decision_id"] is not None else None,
        source_id=str(row["source_id"]) if row["source_id"] is not None else None,
        cron_expr=str(row["cron_expr"]),
        enabled=bool(row["enabled"]),
        last_run_at=parse_dt(row["last_run_at"]),
        next_run_at=parse_dt(row["next_run_at"]),
        last_status=str(row["last_status"]) if row["last_status"] is not None else None,
        last_result=json.loads(str(row["last_result_json"] or "{}")),
        created_at=parse_dt_req(row["created_at"]),
        updated_at=parse_dt_req(row["updated_at"]),
    )


class PostgresWatchesMixin(PostgresBase):
    async def create_watch(self, watch: Watch) -> Watch:
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO watches (
                    watch_id, project_id, name, semantic_entry_id, decision_id, source_id,
                    cron_expr, enabled, last_run_at, next_run_at, last_status,
                    last_result_json, created_at, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)""",
                watch.watch_id,
                watch.project_id,
                watch.name,
                watch.semantic_entry_id,
                watch.decision_id,
                watch.source_id,
                watch.cron_expr,
                int(watch.enabled),
                iso_utc(watch.last_run_at),
                iso_utc(watch.next_run_at),
                watch.last_status,
                json.dumps(watch.last_result),
                iso_utc(watch.created_at),
                iso_utc(watch.updated_at),
            )
        return watch

    async def get_watch(self, watch_id: str) -> Watch | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM watches WHERE watch_id=$1", watch_id)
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
            args.append(project_id)
            clauses.append(f"project_id=${len(args)}")
        if source_id is not None:
            args.append(source_id)
            clauses.append(f"source_id=${len(args)}")
        if decision_id is not None:
            args.append(decision_id)
            clauses.append(f"decision_id=${len(args)}")
        if enabled_only:
            clauses.append("enabled=1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM watches {where} ORDER BY created_at DESC, watch_id DESC", *args
            )
        return [_row_to_watch(r) for r in rows]

    async def list_due_watches(self, now: datetime) -> list[Watch]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM watches WHERE enabled=1 AND next_run_at IS NOT NULL "
                "AND next_run_at <= $1 ORDER BY next_run_at ASC",
                iso_utc(now),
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
                cols[k] = iso_utc(v)
            elif k == "last_result":
                cols["last_result_json"] = json.dumps(v)
            else:
                cols[k] = v
        keys = list(cols.keys())
        assignments = ", ".join(f"{c}=${i + 1}" for i, c in enumerate(keys))
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE watches SET {assignments} WHERE watch_id=${len(keys) + 1} RETURNING *",
                *(cols[k] for k in keys),
                watch_id,
            )
        return _row_to_watch(row) if row is not None else None

    async def delete_watch(self, watch_id: str) -> bool:
        async with self._acquire() as conn:
            tag = await conn.execute("DELETE FROM watches WHERE watch_id=$1", watch_id)
        return row_count(tag) == 1
