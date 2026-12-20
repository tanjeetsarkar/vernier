"""Persist source measurements, citation yield, and reversible routing policy."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import TYPE_CHECKING, get_args

from omni_bi.investigation_models import EntitySchema
from omni_bi.models import new_id, utcnow
from omni_bi.store.base import ProjectConflictError
from omni_bi.store.sqlite_project_schema import require_project
from omni_bi.telemetry import (
    SourceOutcome,
    SourceTelemetry,
    exceeds_block_threshold,
    valid_source_key,
)

if TYPE_CHECKING:
    from omni_bi.store.sqlite_base import SQLiteBase
else:
    SQLiteBase = object

_ENTITY_TYPES = {"*", *get_args(EntitySchema)}

_DDL = (
    """CREATE TABLE source_telemetry (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        total_calls INTEGER NOT NULL DEFAULT 0,
        success_calls INTEGER NOT NULL DEFAULT 0,
        blocked_calls INTEGER NOT NULL DEFAULT 0,
        cited_in_decisions INTEGER NOT NULL DEFAULT 0,
        avg_latency_ms REAL NOT NULL DEFAULT 0.0,
        reliability_score REAL NOT NULL DEFAULT 0.5,
        demoted INTEGER NOT NULL DEFAULT 0,
        weight_adaptation_id TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (project_id, source_key, entity_type)
    )""",
    """CREATE TABLE source_call_observations (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        observation_id TEXT NOT NULL,
        PRIMARY KEY (project_id, observation_id)
    )""",
    """CREATE TABLE source_evidence (
        project_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        source_key TEXT NOT NULL,
        PRIMARY KEY (project_id, source_id, source_key),
        FOREIGN KEY (project_id, source_id) REFERENCES project_sources(project_id, source_id)
            ON DELETE CASCADE
    )""",
    """CREATE TABLE source_decision_citations (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        decision_id TEXT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
        source_key TEXT NOT NULL,
        PRIMARY KEY (project_id, decision_id, source_key)
    )""",
)


def migrate_telemetry(conn: sqlite3.Connection) -> None:
    for ddl in _DDL:
        conn.execute(ddl)


def _ensure_source(conn: sqlite3.Connection, key: tuple[str, str, str], now: str) -> sqlite3.Row:
    conn.execute(
        "INSERT INTO source_telemetry(project_id, source_key, entity_type, updated_at)"
        " VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (*key, now),
    )
    return conn.execute(
        "SELECT * FROM source_telemetry WHERE project_id=? AND source_key=? AND entity_type=?",
        key,
    ).fetchone()


def _score(total: int, success: int, blocked: int, cited: int) -> float:
    denominator = max(1, total)
    return (
        0.45 * success / denominator
        + 0.35 * (1 - blocked / denominator)
        + 0.20 * min(1.0, cited / denominator)
    )


def _weight_change(
    conn: sqlite3.Connection,
    key: tuple[str, str, str],
    before: bool,
    after: bool,
    run_id: str | None,
    now: str,
) -> str:
    project_id, source_key, entity_type = key
    adaptation_id = new_id("adp")
    identity = {"source_key": source_key, "entity_type": entity_type}
    conn.execute(
        "INSERT INTO adaptations (id, project_id, kind, summary, target_id, before_json,"
        " after_json, evidence_run_ids_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            adaptation_id,
            project_id,
            "source_weight",
            "Demoted a frequently blocked source" if after else "Restored source eligibility",
            source_key,
            json.dumps({**identity, "demoted": before}),
            json.dumps({**identity, "demoted": after}),
            json.dumps([run_id] if run_id is not None else []),
            now,
        ),
    )
    return adaptation_id


def restore_source_weight(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Restore the routing flag, not observations. Caller marks rollback in the same transaction."""
    before, after = json.loads(row["before_json"]), json.loads(row["after_json"])
    result = conn.execute(
        "UPDATE source_telemetry SET demoted=?, weight_adaptation_id=NULL, updated_at=?"
        " WHERE project_id=? AND source_key=? AND entity_type=?"
        " AND demoted=? AND weight_adaptation_id=?",
        (
            before["demoted"],
            utcnow().isoformat(),
            row["project_id"],
            after["source_key"],
            after["entity_type"],
            after["demoted"],
            row["id"],
        ),
    )
    if result.rowcount != 1:
        raise ProjectConflictError("automatic source weight is no longer current")


class TelemetryMixin(SQLiteBase):
    async def list_source_telemetry(self, project_id: str) -> list[SourceTelemetry]:
        def work() -> list[SourceTelemetry]:
            require_project(self._conn, project_id)
            rows = self._conn.execute(
                "SELECT project_id, source_key, entity_type, total_calls, success_calls,"
                " blocked_calls, cited_in_decisions, avg_latency_ms, reliability_score,"
                " demoted, updated_at FROM source_telemetry WHERE project_id=?"
                " ORDER BY reliability_score DESC, source_key, entity_type",
                (project_id,),
            )
            return [SourceTelemetry.model_validate(dict(row)) for row in rows]

        return await self._call(work)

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

        def work(conn: sqlite3.Connection) -> None:
            if observation_id is not None:
                inserted = conn.execute(
                    "INSERT INTO source_call_observations VALUES (?, ?) ON CONFLICT DO NOTHING",
                    (project_id, observation_id),
                )
                if not inserted.rowcount:
                    return
            now = utcnow().isoformat()
            row = _ensure_source(conn, key, now)
            total = row["total_calls"] + 1
            success = row["success_calls"] + (outcome == "success")
            blocked = row["blocked_calls"] + (outcome == "blocked")
            latency = row["avg_latency_ms"] + (latency_ms - row["avg_latency_ms"]) / total
            was_threshold = exceeds_block_threshold(row["total_calls"], row["blocked_calls"])
            threshold = exceeds_block_threshold(total, blocked)
            demoted, adaptation_id = bool(row["demoted"]), row["weight_adaptation_id"]
            if threshold != was_threshold and threshold != demoted:
                adaptation_id = _weight_change(conn, key, demoted, threshold, run_id, now)
                demoted = threshold
            conn.execute(
                "UPDATE source_telemetry SET total_calls=?, success_calls=?, blocked_calls=?,"
                " avg_latency_ms=?, reliability_score=?, demoted=?, weight_adaptation_id=?,"
                " updated_at=? WHERE project_id=? AND source_key=? AND entity_type=?",
                (
                    total,
                    success,
                    blocked,
                    latency,
                    _score(total, success, blocked, row["cited_in_decisions"]),
                    demoted,
                    adaptation_id,
                    now,
                    *key,
                ),
            )

        await self._call_tx(work)

    async def attach_source_evidence(
        self, project_id: str, document_id: str, source_keys: set[str]
    ) -> None:
        def work(conn: sqlite3.Connection) -> None:
            conn.executemany(
                "INSERT INTO source_evidence VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (
                    (project_id, document_id, key)
                    for key in sorted(source_keys)
                    if valid_source_key(key)
                ),
            )

        await self._call_tx(work)

    async def record_source_citations(
        self, project_id: str, decision_id: str, source_keys: set[str], document_ids: set[str]
    ) -> None:
        def work(conn: sqlite3.Connection) -> None:
            decision = conn.execute(
                "SELECT project_id FROM decisions WHERE id=?", (decision_id,)
            ).fetchone()
            if decision is None or decision["project_id"] != project_id:
                return
            keys = source_keys.copy()
            for doc_id in sorted(document_ids):
                keys.update(
                    row["source_key"]
                    for row in conn.execute(
                        "SELECT source_key FROM source_evidence WHERE project_id=? AND source_id=?",
                        (project_id, doc_id),
                    )
                )
            now = utcnow().isoformat()
            for source_key in sorted(keys):
                if not valid_source_key(source_key):
                    continue
                inserted = conn.execute(
                    "INSERT INTO source_decision_citations VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                    (project_id, decision_id, source_key),
                )
                if not inserted.rowcount:
                    continue
                key = (project_id, source_key, "*")
                row = _ensure_source(conn, key, now)
                cited = row["cited_in_decisions"] + 1
                score = _score(
                    row["total_calls"], row["success_calls"], row["blocked_calls"], cited
                )
                conn.execute(
                    "UPDATE source_telemetry SET cited_in_decisions=?, reliability_score=?,"
                    " updated_at=? WHERE project_id=? AND source_key=? AND entity_type=?",
                    (cited, score, now, *key),
                )

        await self._call_tx(work)
