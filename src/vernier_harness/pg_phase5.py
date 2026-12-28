"""Phase 5 asyncpg helpers for Harness: `batch_jobs`, structured Reflector queries, learned drafts."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any, cast

import asyncpg

_SAFE_EVENT_TYPES = ("tool_call", "tool_result")


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return raw


class HarnessPhase5PgMixin:
    """Mixin over `HarnessPgStore._pool` for bulk batches and prompt-injection-safe learning."""

    _pool: asyncpg.Pool

    async def create_batch_run(
        self, *, run_id: str, thread_id: str, project_id: str, prompt: str
    ) -> None:
        """Ensure thread and run rows exist for a `bulk_research` sub-job."""
        now_iso = datetime.now(UTC).isoformat()
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO threads (id, title, created_at, updated_at, project_id) "
                    "VALUES ($1,$2,$3,$4,$5) ON CONFLICT (id) DO NOTHING",
                    thread_id,
                    f"Batch: {prompt[:60]}",
                    now_iso,
                    now_iso,
                    project_id,
                )
                await conn.execute(
                    "INSERT INTO runs (id, thread_id, prompt, status, created_at, updated_at, project_id) "
                    "VALUES ($1,$2,$3,'queued',$4,$5,$6) ON CONFLICT (id) DO NOTHING",
                    run_id,
                    thread_id,
                    prompt[:8000],
                    now_iso,
                    now_iso,
                    project_id,
                )

    async def _rollup_batch(
        self, conn: asyncpg.Connection, batch_id: str, now: datetime
    ) -> dict[str, Any]:
        parent = await conn.fetchrow(
            "SELECT * FROM batch_jobs WHERE batch_id=$1 FOR UPDATE", batch_id
        )
        assert parent is not None
        rows = await conn.fetch(
            "SELECT status, COUNT(*) AS cnt FROM batch_job_items WHERE batch_id=$1 GROUP BY status",
            batch_id,
        )
        counts = {str(r["status"]): int(r["cnt"]) for r in rows}
        total = int(parent["total_items"])
        completed = counts.get("completed", 0)
        failed = counts.get("failed", 0) + counts.get("dlq", 0)
        in_progress = counts.get("queued", 0) + counts.get("running", 0)
        if str(parent["status"]) == "cancelled":
            status = "cancelled"
        elif in_progress > 0:
            status = "running" if (counts.get("running", 0) > 0 or completed > 0 or failed > 0) else "queued"
        elif total == 0 or completed == total:
            status = "completed"
        elif completed > 0 and failed > 0:
            status = "partial_failed"
        else:
            status = "failed"
        updated = await conn.fetchrow(
            "UPDATE batch_jobs SET status=$1, completed_items=$2, failed_items=$3, updated_at=$4 "
            "WHERE batch_id=$5 RETURNING *",
            status,
            completed,
            failed,
            now,
            batch_id,
        )
        return dict(updated) if updated is not None else {}

    async def claim_batch_item(self, item_id: str) -> tuple[dict[str, Any] | None, bool]:
        now = datetime.now(UTC)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                item = await conn.fetchrow(
                    "SELECT * FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
                )
                if item is None or str(item["status"]) != "queued":
                    return None, False
                batch_id = str(item["batch_id"])
                parent = await conn.fetchrow(
                    "SELECT status, max_in_flight FROM batch_jobs WHERE batch_id=$1 FOR UPDATE",
                    batch_id,
                )
                if parent is None or str(parent["status"]) == "cancelled":
                    return None, False
                running = int(
                    await conn.fetchval(
                        "SELECT COUNT(*) FROM batch_job_items WHERE batch_id=$1 AND status='running'",
                        batch_id,
                    )
                )
                if running >= int(parent["max_in_flight"]):
                    return None, True
                updated = await conn.fetchrow(
                    "UPDATE batch_job_items SET status='running', attempts=attempts+1, updated_at=$1 "
                    "WHERE item_id=$2 RETURNING *",
                    now,
                    item_id,
                )
                await self._rollup_batch(conn, batch_id, now)
                return (dict(updated) if updated is not None else None), False

    async def complete_batch_item(
        self,
        item_id: str,
        *,
        run_id: str | None = None,
        result_json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        now = datetime.now(UTC)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT batch_id FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
                )
                if row is None:
                    return None
                await conn.execute(
                    "UPDATE batch_job_items SET status='completed', run_id=COALESCE($1, run_id), "
                    "result_json=$2::jsonb, error=NULL, updated_at=$3 WHERE item_id=$4",
                    run_id,
                    json.dumps(result_json) if result_json is not None else None,
                    now,
                    item_id,
                )
                return await self._rollup_batch(conn, str(row["batch_id"]), now)

    async def fail_batch_item(
        self, item_id: str, *, error: str, retryable: bool = True
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        now = datetime.now(UTC)
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM batch_job_items WHERE item_id=$1 FOR UPDATE", item_id
                )
                if row is None:
                    return None, None
                next_status = (
                    "queued"
                    if (retryable and int(row["attempts"]) < int(row["max_retries"]))
                    else "dlq"
                )
                updated = await conn.fetchrow(
                    "UPDATE batch_job_items SET status=$1, error=$2, updated_at=$3 "
                    "WHERE item_id=$4 RETURNING *",
                    next_status,
                    error[:1000],
                    now,
                    item_id,
                )
                batch = await self._rollup_batch(conn, str(row["batch_id"]), now)
                return (dict(updated) if updated is not None else None), batch

    async def load_structured_run_observations(
        self, run_id: str
    ) -> tuple[str, list[dict[str, Any]], list[str]] | None:
        """Load strictly structured tool metadata (NO raw HTML, doc bodies, or stdout summaries)."""
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            run = await conn.fetchrow(
                "SELECT project_id, status FROM runs WHERE id=$1", run_id
            )
            if run is None or str(run["status"]) != "completed":
                return None
            project_id = str(run["project_id"])
            ev_rows = await conn.fetch(
                "SELECT event_type, payload_json FROM run_events "
                "WHERE run_id=$1 AND event_type = ANY($2::text[]) ORDER BY seq ASC",
                run_id,
                list(_SAFE_EVENT_TYPES),
            )
            ds_rows = await conn.fetch(
                "SELECT name FROM datasets WHERE project_id=$1", project_id
            )
        events: list[dict[str, Any]] = []
        for row in ev_rows:
            raw = _parse_json(row["payload_json"], {})
            if not isinstance(raw, dict):
                continue
            ev_type = str(row["event_type"])
            if ev_type == "tool_call":
                safe_details = {}
                raw_details = raw.get("details")
                if isinstance(raw_details, list):
                    for d in raw_details:
                        if isinstance(d, dict) and d.get("label") in ("SQL", "sql", "Purpose", "purpose"):
                            safe_details[str(d["label"]).lower()] = str(d.get("value") or "")[:500]
                events.append(
                    {
                        "event_type": "tool_call",
                        "step_id": str(raw.get("step_id") or ""),
                        "tool": str(raw.get("tool") or ""),
                        "details": safe_details,
                    }
                )
            elif ev_type == "tool_result":
                # Deliberately drop `summary`, `details`, and `citations` to prevent injection.
                events.append(
                    {
                        "event_type": "tool_result",
                        "step_id": str(raw.get("step_id") or ""),
                        "tool": str(raw.get("tool") or ""),
                        "ok": raw.get("ok") is True,
                        "sql_failure": str(raw.get("sql_failure") or ""),
                    }
                )
        tables = [str(r["name"]).casefold() for r in ds_rows if r["name"]]
        return project_id, events, tables

    async def find_repeated_tool_sequences(
        self, project_id: str, *, min_count: int = 3
    ) -> list[tuple[tuple[str, ...], list[str]]]:
        """Find successful tool-name sequences (`len >= 2`) appearing >= `min_count` times."""
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            rows = await conn.fetch(
                """SELECT e.run_id, e.payload_json
                   FROM run_events e
                   JOIN runs r ON r.id = e.run_id
                   WHERE r.project_id = $1 AND r.status = 'completed'
                     AND e.event_type = 'tool_result'
                   ORDER BY r.created_at DESC, e.seq ASC""",
                project_id,
            )
        by_run: dict[str, list[str]] = {}
        for row in rows:
            raw = _parse_json(row["payload_json"], {})
            if isinstance(raw, dict) and raw.get("ok") is True:
                tool = str(raw.get("tool") or "").strip()
                if tool:
                    by_run.setdefault(str(row["run_id"]), []).append(tool)
        seq_counts: Counter[tuple[str, ...]] = Counter()
        seq_runs: dict[tuple[str, ...], list[str]] = {}
        for rid, tools in by_run.items():
            if len(tools) >= 2:
                sig = tuple(tools[:8])
                seq_counts[sig] += 1
                seq_runs.setdefault(sig, []).append(rid)
        return [
            (sig, seq_runs[sig][:10])
            for sig, cnt in seq_counts.items()
            if cnt >= min_count
        ]

    async def upsert_learned_skill_draft(
        self,
        *,
        plugin_id: str,
        display_name: str,
        project_id: str,
        skill_name: str,
        description: str,
        skill_md: str,
        bundle_sha256: str,
        allowed_tools: list[str],
        trigger: str,
        evidence_run_ids: list[str],
    ) -> bool:
        """Persist a learned skill strictly as `status='draft'`, `origin='learned'`.

        Never overwrites an already `active` or non-learned plugin.
        """
        now = datetime.now(UTC)
        skill_id = f"{plugin_id}:{skill_name}"
        manifest = {
            "plugin_id": plugin_id,
            "display_name": display_name[:120],
            "version": "1.0.0",
            "description": description[:1024],
            "source_type": "learned",
            "source_uri": None,
            "trust_tier": "tier_a_declarative",
            "skills": [skill_id],
            "commands": [],
            "agents": [],
            "has_scripts": False,
            "has_hooks": False,
            "has_mcp": False,
            "raw_manifest": {
                "trigger": trigger,
                "evidence_run_ids": evidence_run_ids[:20],
                "base_skill_md": "",
                "skill_rel_dirs": {skill_id: ""},
                "commands_meta": [],
                "agents_meta": [],
                "hooks_meta": [],
                "mcp_meta": {},
                "version_history": [],
            },
        }
        async with self._pool.acquire() as raw_conn:
            conn = cast(asyncpg.Connection, raw_conn)
            async with conn.transaction():
                existing = await conn.fetchrow(
                    "SELECT status, source_type FROM plugins WHERE plugin_id=$1 FOR UPDATE",
                    plugin_id,
                )
                if existing is not None and (
                    str(existing["status"]) != "draft"
                    or str(existing["source_type"]) != "learned"
                ):
                    return False
                await conn.execute(
                    """INSERT INTO plugins (
                        plugin_id, display_name, source_type, source_uri, active_version,
                        active_sha256, trust_tier, status, scope, project_id, manifest_json,
                        approved_by, approved_at, created_at, updated_at
                    ) VALUES ($1,$2,'learned',NULL,'1.0.0',$3,'tier_a_declarative','draft','project',$4,$5::jsonb,NULL,NULL,$6,$7)
                    ON CONFLICT (plugin_id) DO UPDATE SET
                        display_name=EXCLUDED.display_name,
                        active_sha256=EXCLUDED.active_sha256,
                        manifest_json=EXCLUDED.manifest_json,
                        updated_at=EXCLUDED.updated_at""",
                    plugin_id,
                    display_name[:120],
                    bundle_sha256,
                    project_id,
                    json.dumps(manifest),
                    now,
                    now,
                )
                await conn.execute(
                    """INSERT INTO skills (
                        skill_id, plugin_id, name, description, version, bundle_sha256,
                        allowed_tools_json, has_scripts, has_hooks, origin, status,
                        scope, project_id, skill_md, resources_json, created_at, updated_at
                    ) VALUES ($1,$2,$3,$4,'1.0.0',$5,$6::jsonb,FALSE,FALSE,'learned','draft','project',$7,$8,'[]'::jsonb,$9,$10)
                    ON CONFLICT (skill_id) DO UPDATE SET
                        description=EXCLUDED.description,
                        bundle_sha256=EXCLUDED.bundle_sha256,
                        allowed_tools_json=EXCLUDED.allowed_tools_json,
                        skill_md=EXCLUDED.skill_md,
                        updated_at=EXCLUDED.updated_at""",
                    skill_id,
                    plugin_id,
                    skill_name,
                    description[:1024],
                    bundle_sha256,
                    json.dumps(allowed_tools),
                    project_id,
                    skill_md,
                    now,
                    now,
                )
        return True
