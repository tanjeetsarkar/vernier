"""SQLite persistence for `project_memberships` and Fernet `encrypted_secrets`."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from omni_bi.store.sqlite_base import SQLiteBase

SECURITY_DDL = """
CREATE TABLE IF NOT EXISTS project_memberships (
    project_id TEXT NOT NULL REFERENCES projects(id),
    subject TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, subject)
);

CREATE TABLE IF NOT EXISTS encrypted_secrets (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, key)
);
"""


class SecurityMixin(SQLiteBase):
    """Per-project RBAC memberships and Fernet-encrypted secret overrides."""

    def _init_schema(self) -> None:
        super()._init_schema()
        with self._lock:
            self._conn.executescript(SECURITY_DDL)

    async def set_project_membership(
        self, project_id: str, subject: str, role: str, created_at: datetime
    ) -> None:
        ts = created_at.astimezone(UTC).isoformat()
        await self._call(
            lambda: self._conn.execute(
                """INSERT INTO project_memberships (project_id, subject, role, created_at)
                VALUES (?,?,?,?)
                ON CONFLICT(project_id, subject) DO UPDATE SET role=excluded.role""",
                (project_id, subject, role, ts),
            )
        )

    async def get_project_membership(self, project_id: str, subject: str) -> str | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT role FROM project_memberships WHERE project_id=? AND subject=?",
                (project_id, subject),
            ).fetchone()
        )
        return str(row["role"]) if row is not None else None

    async def list_project_memberships(self, project_id: str) -> list[dict[str, str]]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT project_id, subject, role, created_at FROM project_memberships "
                "WHERE project_id=? ORDER BY subject",
                (project_id,),
            ).fetchall()
        )
        return [
            {
                "project_id": str(r["project_id"]),
                "subject": str(r["subject"]),
                "role": str(r["role"]),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    async def delete_project_membership(self, project_id: str, subject: str) -> bool:
        cur = await self._call(
            lambda: self._conn.execute(
                "DELETE FROM project_memberships WHERE project_id=? AND subject=?",
                (project_id, subject),
            )
        )
        return cur.rowcount == 1

    async def put_encrypted_secret(
        self, scope: str, key: str, ciphertext: str, updated_at: datetime
    ) -> None:
        ts = updated_at.astimezone(UTC).isoformat()
        await self._call(
            lambda: self._conn.execute(
                """INSERT INTO encrypted_secrets (scope, key, ciphertext, updated_at)
                VALUES (?,?,?,?)
                ON CONFLICT(scope, key) DO UPDATE SET
                    ciphertext=excluded.ciphertext, updated_at=excluded.updated_at""",
                (scope, key, ciphertext, ts),
            )
        )

    async def get_encrypted_secret(self, scope: str, key: str) -> str | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT ciphertext FROM encrypted_secrets WHERE scope=? AND key=?",
                (scope, key),
            ).fetchone()
        )
        return str(row["ciphertext"]) if row is not None else None

    async def list_encrypted_secret_keys(self, scope: str) -> list[dict[str, str]]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT scope, key, updated_at FROM encrypted_secrets WHERE scope=? ORDER BY key",
                (scope,),
            ).fetchall()
        )
        return [
            {
                "scope": str(r["scope"]),
                "key": str(r["key"]),
                "updated_at": str(r["updated_at"]),
            }
            for r in rows
        ]

    async def delete_encrypted_secret(self, scope: str, key: str) -> bool:
        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "DELETE FROM encrypted_secrets WHERE scope=? AND key=?", (scope, key)
            ).rowcount

        return (await self._call_tx(work)) == 1
