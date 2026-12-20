"""Periodically compact explicitly verified project work inside one SQLite transaction."""

import hashlib
import re
import sqlite3

from omni_bi.models import utcnow
from omni_bi.project_models import AdaptationRecord
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_learning_rows import save_adaptation
from omni_bi.store.sqlite_project_schema import require_project


def _labels(rows: list[sqlite3.Row]) -> str:
    return "; ".join(re.sub(r"\s+", " ", row[0]).strip()[:90] for row in rows)


class WorkingBriefMixin(SQLiteBase):
    async def refresh_working_brief(self, project_id: str) -> None:
        def work(conn: sqlite3.Connection) -> None:
            project = require_project(conn, project_id)
            if project["status"] != "active":
                return
            completed = conn.execute(
                "SELECT count(*) FROM runs WHERE project_id=? AND status='completed'", (project_id,)
            ).fetchone()[0]
            boundary = completed - (completed % 5)
            if boundary < 5:
                return
            key = hashlib.sha256(f"{project_id}:{boundary}".encode()).hexdigest()[:32]
            adaptation = f"adp_{key}"
            if conn.execute("SELECT 1 FROM adaptations WHERE id=?", (adaptation,)).fetchone():
                return
            decisions = conn.execute(
                "SELECT title, run_id FROM decisions WHERE project_id=? AND outcome_status='confirmed'"
                " ORDER BY created_at DESC, id LIMIT 3",
                (project_id,),
            ).fetchall()
            endorsements = conn.execute(
                "SELECT MIN(name), source_run_id FROM ("
                " SELECT name, source_run_id, created_at FROM semantic_entries WHERE project_id=?"
                " AND kind='endorsed_query' AND endorsed=1 AND source_run_id IS NOT NULL"
                " UNION ALL"
                " SELECT name, source_run_id, created_at FROM playbooks WHERE project_id=?"
                " AND status!='disabled' AND source_run_id IS NOT NULL)"
                " GROUP BY source_run_id ORDER BY MAX(created_at) DESC, source_run_id LIMIT 3",
                (project_id, project_id),
            ).fetchall()
            parts = []
            if decisions:
                parts.append(f"Confirmed decisions: {_labels(decisions)}.")
            if endorsements:
                parts.append(f"Endorsed investigations: {_labels(endorsements)}.")
            before = project["goal_summary"]
            after = " ".join(parts)[:400] if parts else before
            now = utcnow()
            if before != after:
                conn.execute(
                    "UPDATE projects SET goal_summary=?, updated_at=? WHERE id=?",
                    (after, now.isoformat(), project_id),
                )
            save_adaptation(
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
                        dict.fromkeys(row[1] for row in (*decisions, *endorsements))
                    ),
                    created_at=now,
                ),
            )

        await self._call_tx(work)
