"""PostgreSQL periodic compaction of verified project work into working briefs."""

from __future__ import annotations

import hashlib
import re

import asyncpg

from omni_bi.models import utcnow
from omni_bi.project_models import AdaptationRecord
from omni_bi.store.postgres_base import PostgresBase, pg_require_project
from omni_bi.store.postgres_learning import pg_save_adaptation


def _labels(rows: list[asyncpg.Record]) -> str:
    return "; ".join(re.sub(r"\s+", " ", str(r[0])).strip()[:90] for r in rows)


class PostgresWorkingBriefMixin(PostgresBase):
    async def refresh_working_brief(self, project_id: str) -> None:
        async with self._tx() as conn:
            project = await pg_require_project(conn, project_id)
            if project["status"] != "active":
                return
            completed = int(
                await conn.fetchval(
                    "SELECT count(*) FROM runs WHERE project_id=$1 AND status='completed'",
                    project_id,
                )
                or 0
            )
            boundary = completed - (completed % 5)
            if boundary < 5:
                return
            key = hashlib.sha256(f"{project_id}:{boundary}".encode()).hexdigest()[:32]
            adaptation = f"adp_{key}"
            if await conn.fetchval("SELECT 1 FROM adaptations WHERE id=$1", adaptation):
                return
            decisions = await conn.fetch(
                "SELECT title, run_id FROM decisions WHERE project_id=$1 AND outcome_status='confirmed'"
                " ORDER BY created_at DESC, id LIMIT 3",
                project_id,
            )
            endorsements = await conn.fetch(
                "SELECT MIN(name), source_run_id FROM ("
                " SELECT name, source_run_id, created_at FROM semantic_entries WHERE project_id=$1"
                " AND kind='endorsed_query' AND endorsed=1 AND source_run_id IS NOT NULL"
                " UNION ALL"
                " SELECT name, source_run_id, created_at FROM playbooks WHERE project_id=$1"
                " AND status!='disabled' AND source_run_id IS NOT NULL) t"
                " GROUP BY source_run_id ORDER BY MAX(created_at) DESC, source_run_id LIMIT 3",
                project_id,
            )
            parts: list[str] = []
            if decisions:
                parts.append(f"Confirmed decisions: {_labels(decisions)}.")
            if endorsements:
                parts.append(f"Endorsed investigations: {_labels(endorsements)}.")
            before = str(project["goal_summary"])
            after = " ".join(parts)[:400] if parts else before
            now = utcnow()
            if before != after:
                await conn.execute(
                    "UPDATE projects SET goal_summary=$1, updated_at=$2 WHERE id=$3",
                    after,
                    now.isoformat(),
                    project_id,
                )
            await pg_save_adaptation(
                conn,
                AdaptationRecord(
                    id=adaptation,
                    project_id=project_id,
                    kind="working_brief",
                    target_id=project_id,
                    summary=f"Reviewed working brief at {boundary} completed runs",
                    before_json={"goal_summary": before},
                    after_json={"goal_summary": after, "completed_count": boundary},
                    evidence_run_ids=list(
                        dict.fromkeys(str(r[1]) for r in (*decisions, *endorsements))
                    ),
                    created_at=now,
                ),
            )
