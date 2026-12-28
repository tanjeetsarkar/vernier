"""PostgreSQL HITL approval and workspace-policy persistence."""

from __future__ import annotations

import json
from typing import Any, Literal

import asyncpg

from omni_bi.models import ApprovalRequest, ExecutionStatus, WorkspaceSettings, utcnow
from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt, parse_dt_req, row_count


def _approval(row: asyncpg.Record) -> ApprovalRequest:
    return ApprovalRequest(
        id=row["id"],
        run_id=row["run_id"],
        action_plugin=row["action_plugin"],
        action_args=json.loads(row["action_args_json"]),
        args_digest=row["args_digest"],
        reason=row["reason"],
        status=row["status"],
        note=row["note"],
        execution_status=row["execution_status"],
        tool_call_id=row["tool_call_id"],
        decided_at=parse_dt(row["decided_at"]),
        created_at=parse_dt_req(row["created_at"]),
    )


class PostgresApprovalMixin(PostgresBase):
    async def create_approval(self, approval: ApprovalRequest) -> None:
        a = approval
        async with self._acquire() as conn:
            await conn.execute(
                "INSERT INTO approvals (id, run_id, action_plugin, action_args_json, args_digest,"
                " reason, status, note, execution_status, tool_call_id, decided_at, created_at)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
                a.id,
                a.run_id,
                a.action_plugin,
                json.dumps(a.action_args, sort_keys=True),
                a.args_digest,
                a.reason,
                a.status,
                a.note,
                a.execution_status,
                a.tool_call_id,
                None,
                iso_utc(a.created_at),
            )

    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM approvals WHERE id=$1", approval_id)
        return _approval(row) if row else None

    async def list_approvals(
        self, status: str | None = None, run_id: str | None = None, *, project_id: str | None = None
    ) -> list[ApprovalRequest]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            params.append(status)
            clauses.append(f"status=${len(params)}")
        if run_id:
            params.append(run_id)
            clauses.append(f"run_id=${len(params)}")
        if project_id is not None:
            params.append(project_id)
            clauses.append(f"run_id IN (SELECT id FROM runs WHERE project_id=${len(params)})")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM approvals{where} ORDER BY created_at", *params
            )
        return [_approval(r) for r in rows]

    async def resolve_approval(
        self, approval_id: str, status: Literal["approved", "rejected"], note: str
    ) -> bool:
        async with self._acquire() as conn:
            tag = await conn.execute(
                "UPDATE approvals SET status=$1, note=$2, decided_at=$3 "
                "WHERE id=$4 AND status='pending'",
                status,
                note,
                utcnow().isoformat(),
                approval_id,
            )
        return row_count(tag) == 1

    async def claim_approval_execution(self, approval_id: str) -> bool:
        """Compare-and-set execution_status not_started -> running for an approved request."""
        async with self._acquire() as conn:
            tag = await conn.execute(
                "UPDATE approvals SET execution_status='running' "
                "WHERE id=$1 AND status='approved' AND execution_status='not_started'",
                approval_id,
            )
        return row_count(tag) == 1

    async def set_approval_execution(self, approval_id: str, status: ExecutionStatus) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                "UPDATE approvals SET execution_status=$1 WHERE id=$2", status, approval_id
            )

    async def get_workspace_settings(self) -> WorkspaceSettings:
        async with self._acquire() as conn:
            rows = await conn.fetch("SELECT key, value_json FROM workspace_settings")
        return WorkspaceSettings.model_validate(
            {r["key"]: json.loads(r["value_json"]) for r in rows}
        )

    async def set_workspace_settings(self, settings: WorkspaceSettings) -> None:
        async with self._tx() as conn:
            for key, value in settings.model_dump().items():
                await conn.execute(
                    "INSERT INTO workspace_settings (key, value_json) VALUES ($1,$2) "
                    "ON CONFLICT (key) DO UPDATE SET value_json=EXCLUDED.value_json",
                    key,
                    json.dumps(value),
                )
