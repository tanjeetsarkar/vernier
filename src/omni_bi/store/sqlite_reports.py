"""SQLite persistence for versioned `living_reports` and `report_versions`."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from omni_bi.reports.models import LivingReport, ReportBlock, ReportVersionSummary
from omni_bi.store.sqlite_base import SQLiteBase
from omni_bi.store.sqlite_project_schema import require_project


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _row_to_report(row: sqlite3.Row, *, blocks_json: str | None = None, version: int | None = None) -> LivingReport:
    raw_blocks = json.loads(blocks_json if blocks_json is not None else str(row["blocks_json"]))
    return LivingReport(
        report_id=str(row["report_id"]),
        project_id=str(row["project_id"]),
        title=str(row["title"]),
        subject=str(row["subject"]),
        pack_id=str(row["pack_id"]),
        version=version if version is not None else int(row["version"]),
        covered_facets=[str(f) for f in json.loads(str(row["covered_facets_json"]))],
        blocks=[ReportBlock.model_validate(b) for b in raw_blocks],
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _row_to_version_summary(row: sqlite3.Row) -> ReportVersionSummary:
    return ReportVersionSummary(
        report_id=str(row["report_id"]),
        version=int(row["version"]),
        changed_block_ids=[str(i) for i in json.loads(str(row["changed_block_ids_json"]))],
        patch_summary=list(json.loads(str(row["patch_summary_json"]))),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


class ReportsMixin(SQLiteBase):
    """CRUD and version-history operations for `living_reports` and `report_versions`."""

    async def save_living_report(
        self,
        report: LivingReport,
        *,
        changed_block_ids: list[str] | None = None,
        patch_summary: list[dict[str, Any]] | None = None,
        run_id: str | None = None,
    ) -> LivingReport:
        blocks_json = json.dumps([b.model_dump(mode="json") for b in report.blocks])
        facets_json = json.dumps(report.covered_facets)
        changed = (
            list(changed_block_ids)
            if changed_block_ids is not None
            else [b.block_id for b in report.blocks]
        )
        changed_json = json.dumps(changed)
        summary_json = json.dumps(list(patch_summary or []))
        updated_iso = _iso(report.updated_at)

        def work(conn: sqlite3.Connection) -> LivingReport:
            require_project(conn, report.project_id)
            conn.execute(
                """INSERT INTO living_reports (
                    report_id, project_id, title, subject, pack_id, version,
                    covered_facets_json, blocks_json, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(report_id) DO UPDATE SET
                    title=excluded.title,
                    subject=excluded.subject,
                    pack_id=excluded.pack_id,
                    version=excluded.version,
                    covered_facets_json=excluded.covered_facets_json,
                    blocks_json=excluded.blocks_json,
                    updated_at=excluded.updated_at""",
                (
                    report.report_id,
                    report.project_id,
                    report.title,
                    report.subject,
                    report.pack_id,
                    report.version,
                    facets_json,
                    blocks_json,
                    updated_iso,
                    updated_iso,
                ),
            )
            conn.execute(
                """INSERT INTO report_versions (
                    report_id, version, changed_block_ids_json, blocks_json,
                    patch_summary_json, run_id, created_at
                ) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(report_id, version) DO UPDATE SET
                    changed_block_ids_json=excluded.changed_block_ids_json,
                    blocks_json=excluded.blocks_json,
                    patch_summary_json=excluded.patch_summary_json,
                    run_id=excluded.run_id,
                    created_at=excluded.created_at""",
                (
                    report.report_id,
                    report.version,
                    changed_json,
                    blocks_json,
                    summary_json,
                    run_id,
                    updated_iso,
                ),
            )
            return report

        return await self._call_tx(work)

    async def get_latest_report(self, project_id: str) -> LivingReport | None:
        row = await self._call(
            lambda: self._conn.execute(
                "SELECT * FROM living_reports WHERE project_id=? "
                "ORDER BY updated_at DESC, report_id DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        )
        return _row_to_report(row) if row is not None else None

    async def get_report_by_id(
        self, report_id: str, *, project_id: str | None = None
    ) -> LivingReport | None:
        if project_id is not None:
            row = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM living_reports WHERE report_id=? AND project_id=?",
                    (report_id, project_id),
                ).fetchone()
            )
        else:
            row = await self._call(
                lambda: self._conn.execute(
                    "SELECT * FROM living_reports WHERE report_id=?",
                    (report_id,),
                ).fetchone()
            )
        return _row_to_report(row) if row is not None else None

    async def list_report_versions(self, report_id: str) -> list[ReportVersionSummary]:
        rows = await self._call(
            lambda: self._conn.execute(
                "SELECT report_id, version, changed_block_ids_json, patch_summary_json, "
                "run_id, created_at FROM report_versions WHERE report_id=? ORDER BY version ASC",
                (report_id,),
            ).fetchall()
        )
        return [_row_to_version_summary(r) for r in rows]

    async def get_report_version(self, report_id: str, version: int) -> LivingReport | None:
        row = await self._call(
            lambda: self._conn.execute(
                """SELECT r.report_id, r.project_id, r.title, r.subject, r.pack_id,
                          r.covered_facets_json, v.version, v.blocks_json, v.created_at AS updated_at
                   FROM report_versions v
                   JOIN living_reports r ON r.report_id = v.report_id
                   WHERE v.report_id=? AND v.version=?""",
                (report_id, version),
            ).fetchone()
        )
        return (
            _row_to_report(row, blocks_json=str(row["blocks_json"]), version=int(row["version"]))
            if row is not None
            else None
        )
