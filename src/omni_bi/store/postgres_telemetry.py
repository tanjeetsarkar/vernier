"""PostgreSQL persistence for source telemetry, citation yield, and reversible routing policy."""

from __future__ import annotations

import json
import math
from typing import get_args

import asyncpg

from omni_bi.investigation_models import EntitySchema
from omni_bi.models import new_id, utcnow
from omni_bi.store.base import ProjectConflictError
from omni_bi.store.postgres_base import PostgresBase, pg_require_project, row_count
from omni_bi.telemetry import (
    SourceOutcome,
    SourceTelemetry,
    exceeds_block_threshold,
    valid_source_key,
)

_ENTITY_TYPES = {"*", *get_args(EntitySchema)}


async def _ensure_source(
    conn: asyncpg.Connection, key: tuple[str, str, str], now: str
) -> asyncpg.Record:
    await conn.execute(
        "INSERT INTO source_telemetry(project_id, source_key, entity_type, updated_at)"
        " VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
        *key,
        now,
    )
    row = await conn.fetchrow(
        "SELECT * FROM source_telemetry WHERE project_id=$1 AND source_key=$2 AND entity_type=$3"
        " FOR UPDATE",
        *key,
    )
    assert row is not None
    return row


def _score(total: int, success: int, blocked: int, cited: int) -> float:
    denominator = max(1, total)
    return (
        0.45 * success / denominator
        + 0.35 * (1 - blocked / denominator)
        + 0.20 * min(1.0, cited / denominator)
    )


async def _weight_change(
    conn: asyncpg.Connection,
    key: tuple[str, str, str],
    before: bool,
    after: bool,
    run_id: str | None,
    now: str,
) -> str:
    project_id, source_key, entity_type = key
    adaptation_id = new_id("adp")
    identity = {"source_key": source_key, "entity_type": entity_type}
    await conn.execute(
        "INSERT INTO adaptations (id, project_id, kind, summary, target_id, before_json,"
        " after_json, evidence_run_ids_json, created_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
        adaptation_id,
        project_id,
        "source_weight",
        "Demoted a frequently blocked source" if after else "Restored source eligibility",
        source_key,
        json.dumps({**identity, "demoted": before}),
        json.dumps({**identity, "demoted": after}),
        json.dumps([run_id] if run_id is not None else []),
        now,
    )
    return adaptation_id


async def pg_restore_source_weight(conn: asyncpg.Connection, row: asyncpg.Record) -> None:
    before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
    tag = await conn.execute(
        "UPDATE source_telemetry SET demoted=$1, weight_adaptation_id=NULL, updated_at=$2"
        " WHERE project_id=$3 AND source_key=$4 AND entity_type=$5"
        " AND demoted=$6 AND weight_adaptation_id=$7",
        int(bool(before["demoted"])),
        utcnow().isoformat(),
        row["project_id"],
        after["source_key"],
        after["entity_type"],
        int(bool(after["demoted"])),
        row["id"],
    )
    if row_count(tag) != 1:
        raise ProjectConflictError("automatic source weight is no longer current")


class PostgresTelemetryMixin(PostgresBase):
    async def list_source_telemetry(self, project_id: str) -> list[SourceTelemetry]:
        async with self._acquire() as conn:
            await pg_require_project(conn, project_id)
            rows = await conn.fetch(
                "SELECT project_id, source_key, entity_type, total_calls, success_calls,"
                " blocked_calls, cited_in_decisions, avg_latency_ms, reliability_score,"
                " demoted, updated_at FROM source_telemetry WHERE project_id=$1"
                " ORDER BY reliability_score DESC, source_key, entity_type",
                project_id,
            )
        return [SourceTelemetry.model_validate(dict(r)) for r in rows]

    async def record_source_call(
        self,
        project_id: str,
        source_key: str,
        entity_type: str,
        outcome: SourceOutcome,
        latency_ms: float,
        *,
        run_id: str | None = None,
        observation_id: str | None = None,
    ) -> None:
        if not valid_source_key(source_key) or entity_type not in _ENTITY_TYPES:
            raise ValueError("invalid source telemetry key")
        if not math.isfinite(latency_ms) or latency_ms < 0:
            raise ValueError("invalid source telemetry latency")
        key = (project_id, source_key, entity_type)
        async with self._tx() as conn:
            if observation_id is not None:
                tag = await conn.execute(
                    "INSERT INTO source_call_observations (project_id, observation_id) "
                    "VALUES ($1,$2) ON CONFLICT DO NOTHING",
                    project_id,
                    observation_id,
                )
                if row_count(tag) == 0:
                    return
            now = utcnow().isoformat()
            row = await _ensure_source(conn, key, now)
            total = int(row["total_calls"]) + 1
            success = int(row["success_calls"]) + int(outcome == "success")
            blocked = int(row["blocked_calls"]) + int(outcome == "blocked")
            prev_lat = float(row["avg_latency_ms"])
            latency = prev_lat + (latency_ms - prev_lat) / total
            was_threshold = exceeds_block_threshold(int(row["total_calls"]), int(row["blocked_calls"]))
            threshold = exceeds_block_threshold(total, blocked)
            demoted = bool(row["demoted"])
            adaptation_id = row["weight_adaptation_id"]
            if threshold != was_threshold and threshold != demoted:
                adaptation_id = await _weight_change(conn, key, demoted, threshold, run_id, now)
                demoted = threshold
            await conn.execute(
                "UPDATE source_telemetry SET total_calls=$1, success_calls=$2, blocked_calls=$3,"
                " avg_latency_ms=$4, reliability_score=$5, demoted=$6, weight_adaptation_id=$7,"
                " updated_at=$8 WHERE project_id=$9 AND source_key=$10 AND entity_type=$11",
                total,
                success,
                blocked,
                latency,
                _score(total, success, blocked, int(row["cited_in_decisions"])),
                int(demoted),
                adaptation_id,
                now,
                *key,
            )

    async def attach_source_evidence(
        self, project_id: str, document_id: str, source_keys: set[str]
    ) -> None:
        items = [
            (project_id, document_id, key)
            for key in sorted(source_keys)
            if valid_source_key(key)
        ]
        if not items:
            return
        async with self._tx() as conn:
            await conn.executemany(
                "INSERT INTO source_evidence (project_id, source_id, source_key) "
                "VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
                items,
            )

    async def record_source_citations(
        self, project_id: str, decision_id: str, source_keys: set[str], document_ids: set[str]
    ) -> None:
        async with self._tx() as conn:
            dec_project = await conn.fetchval(
                "SELECT project_id FROM decisions WHERE id=$1", decision_id
            )
            if dec_project != project_id:
                return
            keys = source_keys.copy()
            for doc_id in sorted(document_ids):
                ev_rows = await conn.fetch(
                    "SELECT source_key FROM source_evidence WHERE project_id=$1 AND source_id=$2",
                    project_id,
                    doc_id,
                )
                keys.update(str(r["source_key"]) for r in ev_rows)
            now = utcnow().isoformat()
            for source_key in sorted(keys):
                if not valid_source_key(source_key):
                    continue
                tag = await conn.execute(
                    "INSERT INTO source_decision_citations (project_id, decision_id, source_key) "
                    "VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
                    project_id,
                    decision_id,
                    source_key,
                )
                if row_count(tag) == 0:
                    continue
                key = (project_id, source_key, "*")
                row = await _ensure_source(conn, key, now)
                cited = int(row["cited_in_decisions"]) + 1
                score = _score(
                    int(row["total_calls"]),
                    int(row["success_calls"]),
                    int(row["blocked_calls"]),
                    cited,
                )
                await conn.execute(
                    "UPDATE source_telemetry SET cited_in_decisions=$1, reliability_score=$2,"
                    " updated_at=$3 WHERE project_id=$4 AND source_key=$5 AND entity_type=$6",
                    cited,
                    score,
                    now,
                    *key,
                )
