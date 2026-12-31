"""SQLite persistence for v1.2 `local_users`, project token budgets, `audit_events`, and `usage_telemetry`."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import TYPE_CHECKING, Any

from omni_bi.models import utcnow
from omni_bi.security.audit import AuditEvent
from omni_bi.telemetry_usage import (
    ProjectUsageBucket,
    UsageBucket,
    UsageEvent,
    UsageSummary,
    compute_budget_status,
)

if TYPE_CHECKING:
    from omni_bi.store.sqlite_base import SQLiteBase
else:
    SQLiteBase = object


_UNSET: Any = object()


def _parse_prefs(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _row_to_user(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    token_lim = row["monthly_token_limit"] if "monthly_token_limit" in keys else None
    usd_lim = row["monthly_usd_limit"] if "monthly_usd_limit" in keys else None
    default_model = row["default_model_id"] if "default_model_id" in keys else None
    prefs_raw = row["preferences_json"] if "preferences_json" in keys else "{}"
    return {
        "user_id": str(row["user_id"]),
        "email": str(row["email"]),
        "password_hash": str(row["password_hash"]),
        "role": str(row["role"]),
        "disabled": bool(row["disabled"]),
        "monthly_token_limit": int(token_lim) if token_lim is not None else None,
        "monthly_usd_limit": float(usd_lim) if usd_lim is not None else None,
        "default_model_id": str(default_model) if default_model is not None else None,
        "preferences": _parse_prefs(prefs_raw),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _row_to_audit(row: sqlite3.Row) -> AuditEvent:
    raw_details = row["details_json"]
    try:
        details = json.loads(raw_details) if raw_details else {}
    except json.JSONDecodeError:
        details = {}
    return AuditEvent.model_validate(
        {
            "event_id": str(row["event_id"]),
            "timestamp": str(row["timestamp"]),
            "actor_id": str(row["actor_id"]),
            "actor_role": str(row["actor_role"]),
            "action": str(row["action"]),
            "target_type": str(row["target_type"]),
            "target_id": str(row["target_id"]) if row["target_id"] is not None else None,
            "project_id": str(row["project_id"]) if row["project_id"] is not None else None,
            "outcome": str(row["outcome"]),
            "details": details if isinstance(details, dict) else {},
        }
    )


class GovernanceMixin(SQLiteBase):
    """Local user accounts, project monthly token caps, append-only audit log, and usage telemetry."""

    async def create_local_user(
        self,
        email: str,
        password_hash: str,
        role: str,
        *,
        monthly_token_limit: int | None = None,
        monthly_usd_limit: float | None = None,
        default_model_id: str | None = None,
        preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized = email.strip().lower()
        if not normalized:
            raise ValueError("email cannot be empty")
        now = utcnow().isoformat()
        user_id = f"usr_{uuid.uuid4().hex[:12]}"
        prefs_json = json.dumps(preferences or {})

        def work(conn: sqlite3.Connection) -> dict[str, Any]:
            try:
                conn.execute(
                    """INSERT INTO local_users
                    (user_id, email, password_hash, role, disabled,
                     monthly_token_limit, monthly_usd_limit, default_model_id,
                     preferences_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)""",
                    (
                        user_id,
                        normalized,
                        password_hash,
                        role,
                        monthly_token_limit,
                        monthly_usd_limit,
                        default_model_id,
                        prefs_json,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"user {normalized!r} already exists") from exc
            row = conn.execute(
                "SELECT * FROM local_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            assert row is not None
            return _row_to_user(row)

        return await self._call_tx(work)

    async def get_local_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM local_users WHERE user_id = ?", (user_id,)
            ).fetchone()
        )
        return _row_to_user(row) if row is not None else None

    async def get_local_user_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = email.strip().lower()
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM local_users WHERE email = ?", (normalized,)
            ).fetchone()
        )
        return _row_to_user(row) if row is not None else None

    async def update_local_user(
        self,
        user_id: str,
        *,
        role: Any = _UNSET,
        disabled: Any = _UNSET,
        password_hash: Any = _UNSET,
        monthly_token_limit: Any = _UNSET,
        monthly_usd_limit: Any = _UNSET,
        default_model_id: Any = _UNSET,
        preferences: Any = _UNSET,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if role is not _UNSET:
            sets.append("role = ?")
            params.append(str(role))
        if disabled is not _UNSET:
            sets.append("disabled = ?")
            params.append(1 if disabled else 0)
        if password_hash is not _UNSET:
            sets.append("password_hash = ?")
            params.append(str(password_hash))
        if monthly_token_limit is not _UNSET:
            sets.append("monthly_token_limit = ?")
            params.append(int(monthly_token_limit) if monthly_token_limit is not None else None)
        if monthly_usd_limit is not _UNSET:
            sets.append("monthly_usd_limit = ?")
            params.append(float(monthly_usd_limit) if monthly_usd_limit is not None else None)
        if default_model_id is not _UNSET:
            sets.append("default_model_id = ?")
            params.append(str(default_model_id) if default_model_id is not None else None)
        if preferences is not _UNSET:
            sets.append("preferences_json = ?")
            params.append(json.dumps(preferences or {}))
        if not sets:
            return await self.get_local_user_by_id(user_id)
        sets.append("updated_at = ?")
        params.append(utcnow().isoformat())
        params.append(user_id)

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            cur = conn.execute(
                f"UPDATE local_users SET {', '.join(sets)} WHERE user_id = ?", params
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM local_users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return _row_to_user(row) if row is not None else None

        return await self._call_tx(work)

    async def count_active_admins(self) -> int:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT COUNT(*) AS n FROM local_users WHERE role = 'admin' AND disabled = 0"
            ).fetchone()
        )
        return int(row["n"]) if row is not None else 0

    async def set_local_user_role(self, email: str, role: str) -> dict[str, Any] | None:
        normalized = email.strip().lower()
        now = utcnow().isoformat()

        def work(conn: sqlite3.Connection) -> dict[str, Any] | None:
            cur = conn.execute(
                "UPDATE local_users SET role = ?, updated_at = ? WHERE email = ?",
                (role, now, normalized),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM local_users WHERE email = ?", (normalized,)
            ).fetchone()
            return _row_to_user(row) if row is not None else None

        return await self._call_tx(work)

    async def list_local_users(self) -> list[dict[str, Any]]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT user_id, email, '' AS password_hash, role, disabled, "
                "monthly_token_limit, monthly_usd_limit, default_model_id, preferences_json, "
                "created_at, updated_at FROM local_users ORDER BY email"
            ).fetchall()
        )
        return [
            {k: v for k, v in _row_to_user(row).items() if k != "password_hash"}
            for row in rows
        ]

    async def sum_user_usage_for_month(self, user_id: str, month: str) -> tuple[int, float]:
        row = await self._call(
            lambda: self._conn.execute(
                """SELECT COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry
                WHERE user_id = ? AND month = ? AND event_kind = 'llm'""",
                (user_id, month),
            ).fetchone()
        )
        if row is None:
            return 0, 0.0
        return int(row["t"] or 0), round(float(row["cost"] or 0.0), 8)

    async def list_user_usage_by_month(self, month: str) -> dict[str, tuple[int, float]]:
        rows = await self._call(
            lambda: self._conn.execute(
                """SELECT user_id,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry
                WHERE month = ? AND event_kind = 'llm'
                GROUP BY user_id""",
                (month,),
            ).fetchall()
        )
        return {
            str(r["user_id"]): (int(r["t"] or 0), round(float(r["cost"] or 0.0), 8))
            for r in rows
        }

    async def get_project_monthly_budget(self, project_id: str) -> int | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT monthly_token_budget FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        )
        if row is None or row["monthly_token_budget"] is None:
            return None
        return int(row["monthly_token_budget"])

    async def set_project_monthly_budget(self, project_id: str, tokens: int | None) -> bool:
        now = utcnow().isoformat()

        def work(conn: sqlite3.Connection) -> int:
            return conn.execute(
                "UPDATE projects SET monthly_token_budget = ?, updated_at = ? WHERE id = ?",
                (tokens, now, project_id),
            ).rowcount

        return (await self._call_tx(work)) == 1

    async def append_audit_event(self, event: AuditEvent) -> None:
        await self._call(
            self._conn.execute,
            """INSERT INTO audit_events
            (event_id, timestamp, actor_id, actor_role, action, target_type,
             target_id, project_id, outcome, details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.event_id,
                event.timestamp.isoformat(),
                event.actor_id,
                event.actor_role,
                event.action,
                event.target_type,
                event.target_id,
                event.project_id,
                event.outcome,
                json.dumps(event.details, sort_keys=True),
            ),
        )

    async def list_audit_events(
        self,
        *,
        action: str | None = None,
        actor_id: str | None = None,
        project_id: str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        clauses: list[str] = []
        params: list[Any] = []
        if action:
            clauses.append("action = ?")
            params.append(action)
        if actor_id:
            clauses.append("actor_id = ?")
            params.append(actor_id)
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if since:
            clauses.append("timestamp >= ?")
            params.append(since)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        capped = max(1, min(int(limit), 1000))
        params.append(capped)
        rows = await self._call(
            lambda: self._conn.execute(
                f"SELECT * FROM audit_events{where} ORDER BY timestamp DESC, event_id DESC LIMIT ?",
                params,
            ).fetchall()
        )
        return [_row_to_audit(row) for row in rows]

    async def append_usage_event(self, event: UsageEvent) -> None:
        await self._call(
            self._conn.execute,
            """INSERT INTO usage_telemetry
            (id, timestamp, month, project_id, user_id, run_id, event_kind, model, tier,
             prompt_tokens, completion_tokens, total_tokens, estimated_cost_usd, latency_ms,
             metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.id,
                event.timestamp.isoformat(),
                event.month,
                event.project_id,
                event.user_id,
                event.run_id,
                event.event_kind,
                event.model,
                event.tier,
                event.prompt_tokens,
                event.completion_tokens,
                event.total_tokens,
                event.estimated_cost_usd,
                event.latency_ms,
                json.dumps(event.metadata, sort_keys=True),
            ),
        )

    async def sum_project_tokens_for_month(self, project_id: str, month: str) -> int:
        row = await self._call(
            lambda: self._conn.execute(
                """SELECT COALESCE(SUM(total_tokens), 0) AS total
                FROM usage_telemetry
                WHERE project_id = ? AND month = ? AND event_kind = 'llm'""",
                (project_id, month),
            ).fetchone()
        )
        return int(row["total"]) if row is not None else 0

    async def summarize_usage(
        self,
        *,
        month: str,
        default_project_monthly_tokens: int,
        warn_at_percent: int,
        models: dict[str, str],
        project_id: str | None = None,
    ) -> UsageSummary:
        def work() -> UsageSummary:
            where = "month = ? AND event_kind = 'llm'"
            params: list[Any] = [month]
            if project_id:
                where += " AND project_id = ?"
                params.append(project_id)

            totals = self._conn.execute(
                f"""SELECT
                    COALESCE(SUM(prompt_tokens), 0) AS p,
                    COALESCE(SUM(completion_tokens), 0) AS c,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry WHERE {where}""",
                params,
            ).fetchone()

            run_where = "month = ? AND event_kind = 'run'"
            run_params: list[Any] = [month]
            if project_id:
                run_where += " AND project_id = ?"
                run_params.append(project_id)
            run_lat = self._conn.execute(
                f"SELECT AVG(latency_ms) AS avg_ms FROM usage_telemetry WHERE {run_where}",
                run_params,
            ).fetchone()

            pipe_where = "substr(started_at, 1, 7) = ?"
            pipe_params: list[Any] = [month]
            dlq_where = "substr(d.created_at, 1, 7) = ?"
            dlq_params: list[Any] = [month]
            if project_id:
                pipe_where += " AND project_id = ?"
                pipe_params.append(project_id)
                dlq_where += " AND p.project_id = ?"
                dlq_params.append(project_id)
            pipe_runs = int(
                self._conn.execute(
                    f"SELECT COUNT(*) AS n FROM pipeline_runs WHERE {pipe_where}", pipe_params
                ).fetchone()["n"]
            )
            dlq_count = int(
                self._conn.execute(
                    f"""SELECT COUNT(*) AS n FROM dlq_records d
                    JOIN pipeline_runs p ON p.run_id = d.pipeline_run_id
                    WHERE {dlq_where}""",
                    dlq_params,
                ).fetchone()["n"]
            )
            dlq_rate = round(dlq_count / pipe_runs, 4) if pipe_runs > 0 else 0.0

            budget_rows = self._conn.execute(
                "SELECT id, monthly_token_budget FROM projects"
            ).fetchall()
            budgets_by_project = {
                str(r["id"]): (
                    None
                    if r["monthly_token_budget"] is None
                    else int(r["monthly_token_budget"])
                )
                for r in budget_rows
            }

            proj_rows = self._conn.execute(
                f"""SELECT COALESCE(project_id, 'global') AS k,
                    COALESCE(SUM(prompt_tokens), 0) AS p,
                    COALESCE(SUM(completion_tokens), 0) AS c,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost,
                    COUNT(*) AS n
                FROM usage_telemetry WHERE {where}
                GROUP BY COALESCE(project_id, 'global') ORDER BY t DESC, k""",
                params,
            ).fetchall()
            by_project: list[ProjectUsageBucket] = []
            for r in proj_rows:
                pid = str(r["k"])
                override = budgets_by_project.get(pid)
                limit = (
                    default_project_monthly_tokens if override is None else int(override)
                )
                status = compute_budget_status(
                    project_id=pid,
                    month=month,
                    tokens_used=int(r["t"]),
                    monthly_token_budget=limit,
                    warn_at_percent=warn_at_percent,
                )
                by_project.append(
                    ProjectUsageBucket(
                        key=pid,
                        prompt_tokens=int(r["p"]),
                        completion_tokens=int(r["c"]),
                        total_tokens=int(r["t"]),
                        estimated_cost_usd=round(float(r["cost"]), 8),
                        event_count=int(r["n"]),
                        monthly_token_budget=status.monthly_token_budget,
                        percent_used=status.percent_used,
                        warn=status.warn,
                        exceeded=status.exceeded,
                    )
                )

            def _group_buckets(col: str) -> list[UsageBucket]:
                rows = self._conn.execute(
                    f"""SELECT COALESCE({col}, 'unknown') AS k,
                        COALESCE(SUM(prompt_tokens), 0) AS p,
                        COALESCE(SUM(completion_tokens), 0) AS c,
                        COALESCE(SUM(total_tokens), 0) AS t,
                        COALESCE(SUM(estimated_cost_usd), 0.0) AS cost,
                        COUNT(*) AS n
                    FROM usage_telemetry WHERE {where}
                    GROUP BY COALESCE({col}, 'unknown') ORDER BY t DESC, k""",
                    params,
                ).fetchall()
                return [
                    UsageBucket(
                        key=str(r["k"]),
                        prompt_tokens=int(r["p"]),
                        completion_tokens=int(r["c"]),
                        total_tokens=int(r["t"]),
                        estimated_cost_usd=round(float(r["cost"]), 8),
                        event_count=int(r["n"]),
                    )
                    for r in rows
                ]

            return UsageSummary(
                month=month,
                total_prompt_tokens=int(totals["p"]),
                total_completion_tokens=int(totals["c"]),
                total_tokens=int(totals["t"]),
                total_estimated_cost_usd=round(float(totals["cost"]), 8),
                avg_run_latency_ms=round(float(run_lat["avg_ms"] or 0.0), 1),
                dlq_rate=dlq_rate,
                by_project=by_project,
                by_user=_group_buckets("user_id"),
                by_model=_group_buckets("model"),
                models=dict(models),
                default_project_monthly_tokens=default_project_monthly_tokens,
            )

        return await self._call(work)
