"""Direct PostgreSQL persistence for Harness checkpoints, bounded memory, skills, and events.

Uses `asyncpg` strictly without importing `omni_bi`. Never reads `encrypted_secrets`.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Self, cast

import asyncpg

from vernier_contracts.jobs import CheckpointState
from vernier_harness.pg_phase5 import HarnessPhase5PgMixin


def normalize_asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql+asyncpg://"):
        return "postgresql://" + dsn.removeprefix("postgresql+asyncpg://")
    if dsn.startswith("postgres://"):
        return "postgresql://" + dsn.removeprefix("postgres://")
    return dsn


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return raw


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    scope: str
    owner_id: str
    content: str
    char_limit: int
    version: int
    updated_by: str
    updated_at: datetime


@dataclass(frozen=True)
class SkillIndexEntry:
    skill_id: str
    plugin_id: str
    name: str
    description: str
    bundle_sha256: str
    allowed_tools: list[str]
    version: str = "1.0.0"
    skill_md: str = ""
    resources: list[str] = field(default_factory=list)
    has_scripts: bool = False
    has_hooks: bool = False
    trust_tier: str = "tier_a_declarative"
    plugin_status: str = "active"
    manifest_json: dict[str, Any] = field(default_factory=dict)


class HarnessPgStore(HarnessPhase5PgMixin):
    """Owns an `asyncpg.Pool` for Harness state tables (`run_checkpoints`, `agent_memory`, ...)."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(cls, dsn: str, *, min_size: int = 2, max_size: int = 8) -> Self:
        pool = await asyncpg.create_pool(
            normalize_asyncpg_dsn(dsn),
            min_size=max(1, min_size),
            max_size=max(min_size, max_size),
        )
        return cls(pool)

    async def ping(self) -> bool:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            return (await conn.fetchval("SELECT 1")) == 1

    async def close(self) -> None:
        await self._pool.close()

    # --- Checkpoints (migration 0010 `run_checkpoints`) -------------------------

    async def save_checkpoint(self, cp: CheckpointState) -> None:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            await conn.execute(
                """INSERT INTO run_checkpoints (
                    run_id, step_index, state, bundle_pins_json, frozen_memory_json,
                    messages_json, observed_ids_json, observed_urls_json,
                    steps_used, tokens_used, active_ms, created_at
                ) VALUES ($1,$2,$3,$4::jsonb,$5::jsonb,$6::jsonb,$7::jsonb,$8::jsonb,$9,$10,$11,$12)
                ON CONFLICT (run_id, step_index) DO UPDATE SET
                    state = EXCLUDED.state,
                    bundle_pins_json = EXCLUDED.bundle_pins_json,
                    frozen_memory_json = EXCLUDED.frozen_memory_json,
                    messages_json = EXCLUDED.messages_json,
                    observed_ids_json = EXCLUDED.observed_ids_json,
                    observed_urls_json = EXCLUDED.observed_urls_json,
                    steps_used = EXCLUDED.steps_used,
                    tokens_used = EXCLUDED.tokens_used,
                    active_ms = EXCLUDED.active_ms,
                    created_at = EXCLUDED.created_at""",
                cp.run_id,
                cp.step_index,
                cp.state,
                json.dumps(cp.bundle_pins_json),
                json.dumps(cp.frozen_memory_json),
                json.dumps(cp.messages_json),
                json.dumps(cp.observed_ids_json),
                json.dumps(cp.observed_urls_json),
                cp.steps_used,
                cp.tokens_used,
                cp.active_ms,
                cp.created_at.astimezone(UTC),
            )

    async def load_latest_checkpoint(self, run_id: str) -> CheckpointState | None:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            row = await conn.fetchrow(
                "SELECT * FROM run_checkpoints WHERE run_id=$1 ORDER BY step_index DESC LIMIT 1",
                run_id,
            )
        if row is None:
            return None
        return CheckpointState(
            run_id=str(row["run_id"]),
            step_index=int(row["step_index"]),
            state=row["state"],
            bundle_pins_json=dict(_parse_json(row["bundle_pins_json"], {})),
            frozen_memory_json=dict(_parse_json(row["frozen_memory_json"], {})),
            messages_json=list(_parse_json(row["messages_json"], [])),
            observed_ids_json=[str(x) for x in _parse_json(row["observed_ids_json"], [])],
            observed_urls_json=[str(x) for x in _parse_json(row["observed_urls_json"], [])],
            steps_used=int(row["steps_used"]),
            tokens_used=int(row["tokens_used"]),
            active_ms=int(row["active_ms"]),
            created_at=row["created_at"],
        )

    # --- Hermes-style bounded memory (migration 0010 `agent_memory`) ------------

    async def get_memory(self, scope: str, owner_id: str) -> MemoryRecord | None:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            row = await conn.fetchrow(
                "SELECT * FROM agent_memory WHERE scope=$1 AND owner_id=$2",
                scope,
                owner_id,
            )
        if row is None:
            return None
        return MemoryRecord(
            memory_id=str(row["memory_id"]),
            scope=str(row["scope"]),
            owner_id=str(row["owner_id"]),
            content=str(row["content"]),
            char_limit=int(row["char_limit"]),
            version=int(row["version"]),
            updated_by=str(row["updated_by"]),
            updated_at=row["updated_at"],
        )

    async def upsert_memory_cas(
        self,
        *,
        scope: str,
        owner_id: str,
        content: str,
        char_limit: int,
        expected_version: int,
        updated_by: str,
    ) -> MemoryRecord | None:
        """Insert version 1 if absent, or atomically update only if `version == expected_version`."""
        now = datetime.now(UTC)
        prefix = "mem_prj_" if scope == "project" else "mem_usr_"
        memory_id = f"{prefix}{owner_id}"
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            if expected_version == 0:
                row = await conn.fetchrow(
                    """INSERT INTO agent_memory (
                        memory_id, scope, owner_id, content, char_limit, version, updated_by, updated_at
                    ) VALUES ($1,$2,$3,$4,$5,1,$6,$7)
                    ON CONFLICT (scope, owner_id) DO NOTHING
                    RETURNING *""",
                    memory_id,
                    scope,
                    owner_id,
                    content,
                    char_limit,
                    updated_by,
                    now,
                )
            else:
                row = await conn.fetchrow(
                    """UPDATE agent_memory
                    SET content=$1, char_limit=$2, version=version+1, updated_by=$3, updated_at=$4
                    WHERE scope=$5 AND owner_id=$6 AND version=$7
                    RETURNING *""",
                    content,
                    char_limit,
                    updated_by,
                    now,
                    scope,
                    owner_id,
                    expected_version,
                )
        if row is None:
            return None
        return MemoryRecord(
            memory_id=str(row["memory_id"]),
            scope=str(row["scope"]),
            owner_id=str(row["owner_id"]),
            content=str(row["content"]),
            char_limit=int(row["char_limit"]),
            version=int(row["version"]),
            updated_by=str(row["updated_by"]),
            updated_at=row["updated_at"],
        )

    # --- Level-0/1/2 Skill index (runtime hot-reload plugins) -------------------

    async def list_active_skills(self, project_id: str) -> list[SkillIndexEntry]:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            rows = await conn.fetch(
                """SELECT s.skill_id, s.plugin_id, s.name, s.description, s.version,
                          s.bundle_sha256, s.allowed_tools_json, s.skill_md,
                          s.resources_json, s.has_scripts, s.has_hooks,
                          p.trust_tier, p.status AS plugin_status, p.manifest_json
                   FROM skills s
                   JOIN plugins p ON p.plugin_id = s.plugin_id
                   WHERE s.status = 'active' AND p.status = 'active'
                     AND (s.scope = 'global' OR s.project_id = $1)
                   ORDER BY s.skill_id ASC""",
                project_id,
            )
        return [
            SkillIndexEntry(
                skill_id=str(r["skill_id"]),
                plugin_id=str(r["plugin_id"]),
                name=str(r["name"]),
                description=str(r["description"]),
                version=str(r["version"]),
                bundle_sha256=str(r["bundle_sha256"]),
                allowed_tools=[str(t) for t in _parse_json(r["allowed_tools_json"], [])],
                skill_md=str(r["skill_md"]),
                resources=[str(x) for x in _parse_json(r["resources_json"], [])],
                has_scripts=bool(r["has_scripts"]),
                has_hooks=bool(r["has_hooks"]),
                trust_tier=str(r["trust_tier"]),
                plugin_status=str(r["plugin_status"]),
                manifest_json=dict(_parse_json(r["manifest_json"], {})),
            )
            for r in rows
        ]

    # --- Runs, events (row-locked monotonic seq), thread memory, telemetry ------

    async def get_run_status(self, run_id: str) -> str | None:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            val = await conn.fetchval("SELECT status FROM runs WHERE id=$1", run_id)
            return str(val) if val is not None else None

    async def update_run_state(
        self,
        run_id: str,
        *,
        status: str | None = None,
        steps_used: int | None = None,
        tokens_used: int | None = None,
        tool_calls_used: int | None = None,
        active_ms: int | None = None,
        error: str | None = None,
    ) -> None:
        sets: list[str] = ["updated_at=$1"]
        params: list[Any] = [datetime.now(UTC).isoformat()]
        for col, val in (
            ("status", status),
            ("steps_used", steps_used),
            ("tokens_used", tokens_used),
            ("tool_calls_used", tool_calls_used),
            ("active_ms", active_ms),
            ("error", error),
        ):
            if val is not None:
                params.append(val)
                sets.append(f"{col}=${len(params)}")
        params.append(run_id)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            await conn.execute(
                f"UPDATE runs SET {', '.join(sets)} WHERE id=${len(params)}", *params
            )

    async def append_event(
        self, run_id: str, event_type: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Match Core's `FOR UPDATE` row lock so `run_events.seq` stays gapless and monotonic."""
        created = datetime.now(UTC).isoformat()
        body = json.dumps(payload, default=str)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                await conn.fetchval("SELECT id FROM runs WHERE id=$1 FOR UPDATE", run_id)
                seq = int(
                    await conn.fetchval(
                        "SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=$1",
                        run_id,
                    )
                )
                await conn.execute(
                    "INSERT INTO run_events (run_id, seq, event_type, payload_json, created_at) "
                    "VALUES ($1,$2,$3,$4,$5)",
                    run_id,
                    seq,
                    event_type,
                    body,
                    created,
                )
        return {
            "seq": seq,
            "run_id": run_id,
            "event_type": event_type,
            "payload": json.loads(body),
            "created_at": created,
        }

    async def get_thread_memory_and_recent_turns(
        self, thread_id: str, exclude_run_id: str, limit: int = 3
    ) -> tuple[str, list[dict[str, str]]]:
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            summary = await conn.fetchval(
                "SELECT rolling_summary FROM thread_memory WHERE thread_id=$1", thread_id
            )
            rows = await conn.fetch(
                """SELECT prompt, final_answer FROM runs
                WHERE thread_id=$1 AND id!=$2 AND status='completed' AND final_answer IS NOT NULL
                ORDER BY created_at DESC LIMIT $3""",
                thread_id,
                exclude_run_id,
                limit,
            )
        turns: list[dict[str, str]] = []
        for row in reversed(rows):
            turns.append({"role": "user", "content": str(row["prompt"])})
            turns.append({"role": "assistant", "content": str(row["final_answer"])[:1500]})
        return (str(summary).strip() if summary else ""), turns

    async def get_runtime_limits(self) -> dict[str, Any]:
        """Read non-secret global operational limits from `runtime_settings` (never reads keys)."""
        try:
            async with self._pool.acquire() as raw_conn:
                conn = cast(asyncpg.Connection, raw_conn)
                rows = await conn.fetch(
                    "SELECT key, value_json FROM runtime_settings "
                    "WHERE scope='global' AND category='limits'"
                )
        except Exception:
            return {}
        return {str(r["key"]): _parse_json(r["value_json"], None) for r in rows}

    async def record_llm_usage(
        self,
        *,
        project_id: str,
        user_id: str,
        run_id: str,
        model: str,
        tier: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
        estimated_cost_usd: float = 0.0,
        cached_tokens: int = 0,
    ) -> None:
        now = datetime.now(UTC)
        total = prompt_tokens + completion_tokens
        meta = json.dumps({"cached_tokens": max(0, int(cached_tokens))}) if cached_tokens else "{}"
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            await conn.execute(
                """INSERT INTO usage_telemetry (
                    id, timestamp, month, project_id, user_id, run_id, event_kind, model, tier,
                    prompt_tokens, completion_tokens, total_tokens, estimated_cost_usd,
                    latency_ms, metadata_json
                ) VALUES ($1,$2,$3,$4,$5,$6,'llm',$7,$8,$9,$10,$11,$12,$13,$14)""",
                f"usg_{uuid.uuid4().hex}",
                now.isoformat(),
                now.strftime("%Y-%m"),
                project_id,
                user_id,
                run_id,
                model,
                tier,
                prompt_tokens,
                completion_tokens,
                total,
                round(max(0.0, float(estimated_cost_usd)), 8),
                latency_ms,
                meta,
            )
