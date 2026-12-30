"""PostgreSQL persistence for `local_users`, project token budgets, `audit_events`, `usage_telemetry`."""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg

from omni_bi.models import utcnow
from omni_bi.security.audit import AuditEvent
from omni_bi.store.postgres_base import PostgresBase, row_count
from omni_bi.telemetry_usage import (
    ProjectUsageBucket,
    UsageBucket,
    UsageEvent,
    UsageSummary,
    compute_budget_status,
)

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


def _row_to_user(row: asyncpg.Record) -> dict[str, Any]:
    keys = set(row.keys())
    token_lim = row["monthly_token_limit"] if "monthly_token_limit" in keys else None
    usd_lim = row["monthly_usd_limit"] if "monthly_usd_limit" in keys else None
    default_model = row["default_model_id"] if "default_model_id" in keys else None
    prefs_raw = row["preferences_json"] if "preferences_json" in keys else {}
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


def _row_to_audit(row: asyncpg.Record) -> AuditEvent:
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


class PostgresGovernanceMixin(PostgresBase):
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
        async with self._acquire() as conn:
            try:
                row = await conn.fetchrow(
                    """INSERT INTO local_users
                    (user_id, email, password_hash, role, disabled,
                     monthly_token_limit, monthly_usd_limit, default_model_id,
                     preferences_json, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, 0, $5, $6, $7, $8::jsonb, $9, $10) RETURNING *""",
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
                )
            except asyncpg.UniqueViolationError as exc:
                raise ValueError(f"user {normalized!r} already exists") from exc
        assert row is not None
        return _row_to_user(row)

    async def get_local_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM local_users WHERE user_id=$1", user_id)
        return _row_to_user(row) if row is not None else None

    async def get_local_user_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = email.strip().lower()
        async with self._acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM local_users WHERE email=$1", normalized)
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
            params.append(str(role))
            sets.append(f"role=${len(params)}")
        if disabled is not _UNSET:
            params.append(1 if disabled else 0)
            sets.append(f"disabled=${len(params)}")
        if password_hash is not _UNSET:
            params.append(str(password_hash))
            sets.append(f"password_hash=${len(params)}")
        if monthly_token_limit is not _UNSET:
            params.append(int(monthly_token_limit) if monthly_token_limit is not None else None)
            sets.append(f"monthly_token_limit=${len(params)}")
        if monthly_usd_limit is not _UNSET:
            params.append(float(monthly_usd_limit) if monthly_usd_limit is not None else None)
            sets.append(f"monthly_usd_limit=${len(params)}")
        if default_model_id is not _UNSET:
            params.append(str(default_model_id) if default_model_id is not None else None)
            sets.append(f"default_model_id=${len(params)}")
        if preferences is not _UNSET:
            params.append(json.dumps(preferences or {}))
            sets.append(f"preferences_json=${len(params)}::jsonb")
        if not sets:
            return await self.get_local_user_by_id(user_id)
        params.append(utcnow().isoformat())
        sets.append(f"updated_at=${len(params)}")
        params.append(user_id)
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE local_users SET {', '.join(sets)} WHERE user_id=${len(params)} RETURNING *",
                *params,
            )
        return _row_to_user(row) if row is not None else None

    async def count_active_admins(self) -> int:
        async with self._acquire() as conn:
            val = await conn.fetchval(
                "SELECT COUNT(*) FROM local_users WHERE role='admin' AND disabled=0"
            )
        return int(val or 0)

    async def set_local_user_role(self, email: str, role: str) -> dict[str, Any] | None:
        normalized = email.strip().lower()
        now = utcnow().isoformat()
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "UPDATE local_users SET role=$1, updated_at=$2 WHERE email=$3 RETURNING *",
                role,
                now,
                normalized,
            )
        return _row_to_user(row) if row is not None else None

    async def list_local_users(self) -> list[dict[str, Any]]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT user_id, email, '' AS password_hash, role, disabled, "
                "monthly_token_limit, monthly_usd_limit, default_model_id, preferences_json, "
                "created_at, updated_at FROM local_users ORDER BY email"
            )
        return [{k: v for k, v in _row_to_user(r).items() if k != "password_hash"} for r in rows]

    async def sum_user_usage_for_month(self, user_id: str, month: str) -> tuple[int, float]:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """SELECT COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry
                WHERE user_id=$1 AND month=$2 AND event_kind='llm'""",
                user_id,
                month,
            )
        assert row is not None
        return int(row["t"] or 0), round(float(row["cost"] or 0.0), 8)

    async def list_user_usage_by_month(self, month: str) -> dict[str, tuple[int, float]]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                """SELECT user_id,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry
                WHERE month=$1 AND event_kind='llm'
                GROUP BY user_id""",
                month,
            )
        return {
            str(r["user_id"]): (int(r["t"] or 0), round(float(r["cost"] or 0.0), 8))
            for r in rows
        }

    async def get_project_monthly_budget(self, project_id: str) -> int | None:
        async with self._acquire() as conn:
            val = await conn.fetchval(
                "SELECT monthly_token_budget FROM projects WHERE id=$1", project_id
            )
        return int(val) if val is not None else None

    async def set_project_monthly_budget(self, project_id: str, tokens: int | None) -> bool:
        now = utcnow().isoformat()
        async with self._acquire() as conn:
            tag = await conn.execute(
                "UPDATE projects SET monthly_token_budget=$1, updated_at=$2 WHERE id=$3",
                tokens,
                now,
                project_id,
            )
        return row_count(tag) == 1

    async def append_audit_event(self, event: AuditEvent) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO audit_events
                (event_id, timestamp, actor_id, actor_role, action, target_type,
                 target_id, project_id, outcome, details_json)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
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
            params.append(action)
            clauses.append(f"action=${len(params)}")
        if actor_id:
            params.append(actor_id)
            clauses.append(f"actor_id=${len(params)}")
        if project_id:
            params.append(project_id)
            clauses.append(f"project_id=${len(params)}")
        if since:
            params.append(since)
            clauses.append(f"timestamp>=${len(params)}")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        async with self._acquire() as conn:
            rows = await conn.fetch(
                f"SELECT * FROM audit_events{where} "
                f"ORDER BY timestamp DESC, event_id DESC LIMIT ${len(params)}",
                *params,
            )
        return [_row_to_audit(r) for r in rows]

    async def append_usage_event(self, event: UsageEvent) -> None:
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO usage_telemetry
                (id, timestamp, month, project_id, user_id, run_id, event_kind, model, tier,
                 prompt_tokens, completion_tokens, total_tokens, estimated_cost_usd, latency_ms,
                 metadata_json)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)""",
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
            )

    async def sum_project_tokens_for_month(self, project_id: str, month: str) -> int:
        async with self._acquire() as conn:
            total = await conn.fetchval(
                """SELECT COALESCE(SUM(total_tokens), 0)
                FROM usage_telemetry
                WHERE project_id=$1 AND month=$2 AND event_kind='llm'""",
                project_id,
                month,
            )
        return int(total or 0)

    async def summarize_usage(
        self,
        *,
        month: str,
        default_project_monthly_tokens: int,
        warn_at_percent: int,
        models: dict[str, str],
        project_id: str | None = None,
    ) -> UsageSummary:
        async with self._acquire() as conn:
            where = "month=$1 AND event_kind='llm'"
            params: list[Any] = [month]
            if project_id:
                params.append(project_id)
                where += f" AND project_id=${len(params)}"

            totals = await conn.fetchrow(
                f"""SELECT COALESCE(SUM(prompt_tokens), 0) AS p,
                    COALESCE(SUM(completion_tokens), 0) AS c,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost
                FROM usage_telemetry WHERE {where}""",
                *params,
            )
            assert totals is not None

            run_where = "month=$1 AND event_kind='run'"
            run_params: list[Any] = [month]
            if project_id:
                run_params.append(project_id)
                run_where += f" AND project_id=${len(run_params)}"
            avg_ms = await conn.fetchval(
                f"SELECT AVG(latency_ms) FROM usage_telemetry WHERE {run_where}", *run_params
            )

            pipe_where = "substr(started_at, 1, 7)=$1"
            pipe_params: list[Any] = [month]
            dlq_where = "substr(d.created_at, 1, 7)=$1"
            dlq_params: list[Any] = [month]
            if project_id:
                pipe_params.append(project_id)
                pipe_where += f" AND project_id=${len(pipe_params)}"
                dlq_params.append(project_id)
                dlq_where += f" AND p.project_id=${len(dlq_params)}"
            pipe_runs = int(
                await conn.fetchval(
                    f"SELECT COUNT(*) FROM pipeline_runs WHERE {pipe_where}", *pipe_params
                )
                or 0
            )
            dlq_count = int(
                await conn.fetchval(
                    f"""SELECT COUNT(*) FROM dlq_records d
                    JOIN pipeline_runs p ON p.run_id=d.pipeline_run_id
                    WHERE {dlq_where}""",
                    *dlq_params,
                )
                or 0
            )
            dlq_rate = round(dlq_count / pipe_runs, 4) if pipe_runs > 0 else 0.0

            budget_rows = await conn.fetch("SELECT id, monthly_token_budget FROM projects")
            budgets_by_project = {
                str(r["id"]): (
                    None
                    if r["monthly_token_budget"] is None
                    else int(r["monthly_token_budget"])
                )
                for r in budget_rows
            }

            proj_rows = await conn.fetch(
                f"""SELECT COALESCE(project_id, 'global') AS k,
                    COALESCE(SUM(prompt_tokens), 0) AS p,
                    COALESCE(SUM(completion_tokens), 0) AS c,
                    COALESCE(SUM(total_tokens), 0) AS t,
                    COALESCE(SUM(estimated_cost_usd), 0.0) AS cost,
                    COUNT(*) AS n
                FROM usage_telemetry WHERE {where}
                GROUP BY COALESCE(project_id, 'global') ORDER BY t DESC, k""",
                *params,
            )
            by_project: list[ProjectUsageBucket] = []
            for r in proj_rows:
                pid = str(r["k"])
                override = budgets_by_project.get(pid)
                limit = default_project_monthly_tokens if override is None else int(override)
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

            async def _group_buckets(col: str) -> list[UsageBucket]:
                rows = await conn.fetch(
                    f"""SELECT COALESCE({col}, 'unknown') AS k,
                        COALESCE(SUM(prompt_tokens), 0) AS p,
                        COALESCE(SUM(completion_tokens), 0) AS c,
                        COALESCE(SUM(total_tokens), 0) AS t,
                        COALESCE(SUM(estimated_cost_usd), 0.0) AS cost,
                        COUNT(*) AS n
                    FROM usage_telemetry WHERE {where}
                    GROUP BY COALESCE({col}, 'unknown') ORDER BY t DESC, k""",
                    *params,
                )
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

            by_user = await _group_buckets("user_id")
            by_model = await _group_buckets("model")

        return UsageSummary(
            month=month,
            total_prompt_tokens=int(totals["p"]),
            total_completion_tokens=int(totals["c"]),
            total_tokens=int(totals["t"]),
            total_estimated_cost_usd=round(float(totals["cost"]), 8),
            avg_run_latency_ms=round(float(avg_ms or 0.0), 1),
            dlq_rate=dlq_rate,
            by_project=by_project,
            by_user=by_user,
            by_model=by_model,
            models=dict(models),
            default_project_monthly_tokens=default_project_monthly_tokens,
        )
