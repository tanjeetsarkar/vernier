"""Approval (HITL) and workspace-policy persistence, split out of run state for size."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Literal

from omni_bi.models import ApprovalRequest, ExecutionStatus, WorkspaceSettings, utcnow
from omni_bi.store.sqlite_base import SQLiteBase


def _approval(row: sqlite3.Row) -> ApprovalRequest:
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
        decided_at=datetime.fromisoformat(row["decided_at"]) if row["decided_at"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class ApprovalMixin(SQLiteBase):
    async def create_approval(self, approval: ApprovalRequest) -> None:
        a = approval
        await self._call(
            lambda: self._conn.execute(
                "INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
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
                    a.created_at.isoformat(),
                ),
            )
        )

    async def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM approvals WHERE id=?", (approval_id,)
            ).fetchone()
        )
        return _approval(row) if row else None

    async def list_approvals(
        self, status: str | None = None, run_id: str | None = None, *, project_id: str | None = None
    ) -> list[ApprovalRequest]:
        clauses, params = [], []
        if status:
            clauses.append("status=?")
            params.append(status)
        if run_id:
            clauses.append("run_id=?")
            params.append(run_id)
        if project_id is not None:
            clauses.append("run_id IN (SELECT id FROM runs WHERE project_id=?)")
            params.append(project_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM approvals{where} ORDER BY created_at", params
            ).fetchall()
        )
        return [_approval(r) for r in rows]

    async def resolve_approval(
        self, approval_id: str, status: Literal["approved", "rejected"], note: str
    ) -> bool:
        """Compare-and-set pending -> approved/rejected. Exactly one concurrent caller wins."""
        cur = await self._call(
            lambda: self._conn.execute(
                "UPDATE approvals SET status=?, note=?, decided_at=? WHERE id=? AND status='pending'",
                (status, note, utcnow().isoformat(), approval_id),
            )
        )
        return cur.rowcount == 1

    async def claim_approval_execution(self, approval_id: str) -> bool:
        """Compare-and-set execution_status not_started -> running for an approved request."""
        cur = await self._call(
            lambda: self._conn.execute(
                "UPDATE approvals SET execution_status='running' "
                "WHERE id=? AND status='approved' AND execution_status='not_started'",
                (approval_id,),
            )
        )
        return cur.rowcount == 1

    async def set_approval_execution(self, approval_id: str, status: ExecutionStatus) -> None:
        await self._call(
            lambda: self._conn.execute(
                "UPDATE approvals SET execution_status=? WHERE id=?", (status, approval_id)
            )
        )

    # --- workspace policy -------------------------------------------------------------------

    async def get_workspace_settings(self) -> WorkspaceSettings:
        rows = await self._call(
            lambda: self._conn.execute("SELECT key, value_json FROM workspace_settings").fetchall()
        )
        return WorkspaceSettings.model_validate({r[0]: json.loads(r[1]) for r in rows})

    async def set_workspace_settings(self, settings: WorkspaceSettings) -> None:
        def work(conn: sqlite3.Connection) -> None:
            for key, value in settings.model_dump().items():
                conn.execute(
                    "INSERT OR REPLACE INTO workspace_settings VALUES (?,?)",
                    (key, json.dumps(value)),
                )

        await self._call_tx(work)
