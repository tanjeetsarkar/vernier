"""PostgreSQL persistence for `project_memberships` and Fernet `encrypted_secrets`."""

from __future__ import annotations

from datetime import UTC, datetime

from omni_bi.store.postgres_base import PostgresBase, row_count


class PostgresSecurityMixin(PostgresBase):
    async def set_project_membership(
        self, project_id: str, subject: str, role: str, created_at: datetime
    ) -> None:
        ts = created_at.astimezone(UTC).isoformat()
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO project_memberships (project_id, subject, role, created_at)
                VALUES ($1,$2,$3,$4)
                ON CONFLICT(project_id, subject) DO UPDATE SET role=EXCLUDED.role""",
                project_id,
                subject,
                role,
                ts,
            )

    async def get_project_membership(self, project_id: str, subject: str) -> str | None:
        async with self._acquire() as conn:
            val = await conn.fetchval(
                "SELECT role FROM project_memberships WHERE project_id=$1 AND subject=$2",
                project_id,
                subject,
            )
        return str(val) if val is not None else None

    async def list_project_memberships(self, project_id: str) -> list[dict[str, str]]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT project_id, subject, role, created_at FROM project_memberships "
                "WHERE project_id=$1 ORDER BY subject",
                project_id,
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
        async with self._acquire() as conn:
            tag = await conn.execute(
                "DELETE FROM project_memberships WHERE project_id=$1 AND subject=$2",
                project_id,
                subject,
            )
        return row_count(tag) == 1

    async def put_encrypted_secret(
        self, scope: str, key: str, ciphertext: str, updated_at: datetime
    ) -> None:
        ts = updated_at.astimezone(UTC).isoformat()
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO encrypted_secrets (scope, key, ciphertext, updated_at)
                VALUES ($1,$2,$3,$4)
                ON CONFLICT(scope, key) DO UPDATE SET
                    ciphertext=EXCLUDED.ciphertext, updated_at=EXCLUDED.updated_at""",
                scope,
                key,
                ciphertext,
                ts,
            )

    async def get_encrypted_secret(self, scope: str, key: str) -> str | None:
        async with self._acquire() as conn:
            val = await conn.fetchval(
                "SELECT ciphertext FROM encrypted_secrets WHERE scope=$1 AND key=$2",
                scope,
                key,
            )
        return str(val) if val is not None else None

    async def list_encrypted_secret_keys(self, scope: str) -> list[dict[str, str]]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT scope, key, updated_at FROM encrypted_secrets WHERE scope=$1 ORDER BY key",
                scope,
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
        async with self._acquire() as conn:
            tag = await conn.execute(
                "DELETE FROM encrypted_secrets WHERE scope=$1 AND key=$2", scope, key
            )
        return row_count(tag) == 1
