"""PostgreSQL persistence for versioned `living_reports` and `report_versions`."""

from __future__ import annotations

import json
from typing import Any

import asyncpg

from omni_bi.reports.models import LivingReport, ReportBlock, ReportVersionSummary
from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt_req, pg_require_project


def _row_to_report(
    row: asyncpg.Record, *, blocks_json: str | None = None, version: int | None = None
) -> LivingReport:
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
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _row_to_version_summary(row: asyncpg.Record) -> ReportVersionSummary:
    return ReportVersionSummary(
        report_id=str(row["report_id"]),
        version=int(row["version"]),
        changed_block_ids=[str(i) for i in json.loads(str(row["changed_block_ids_json"]))],
        patch_summary=list(json.loads(str(row["patch_summary_json"]))),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        created_at=parse_dt_req(row["created_at"]),
    )


class PostgresReportsMixin(PostgresBase):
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
        updated_iso = iso_utc(report.updated_at)
        async with self._tx() as conn:
            await pg_require_project(conn, report.project_id)
            await conn.execute(
                """INSERT INTO living_reports (
                    report_id, project_id, title, subject, pack_id, version,
                    covered_facets_json, blocks_json, created_at, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                ON CONFLICT(report_id) DO UPDATE SET
                    title=EXCLUDED.title,
                    subject=EXCLUDED.subject,
                    pack_id=EXCLUDED.pack_id,
                    version=EXCLUDED.version,
                    covered_facets_json=EXCLUDED.covered_facets_json,
                    blocks_json=EXCLUDED.blocks_json,
                    updated_at=EXCLUDED.updated_at""",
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
            )
            await conn.execute(
                """INSERT INTO report_versions (
                    report_id, version, changed_block_ids_json, blocks_json,
                    patch_summary_json, run_id, created_at
                ) VALUES ($1,$2,$3,$4,$5,$6,$7)
                ON CONFLICT(report_id, version) DO UPDATE SET
                    changed_block_ids_json=EXCLUDED.changed_block_ids_json,
                    blocks_json=EXCLUDED.blocks_json,
                    patch_summary_json=EXCLUDED.patch_summary_json,
                    run_id=EXCLUDED.run_id,
                    created_at=EXCLUDED.created_at""",
                report.report_id,
                report.version,
                changed_json,
                blocks_json,
                summary_json,
                run_id,
                updated_iso,
            )
        return report

    async def get_latest_report(self, project_id: str) -> LivingReport | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM living_reports WHERE project_id=$1 "
                "ORDER BY updated_at DESC, report_id DESC LIMIT 1",
                project_id,
            )
        return _row_to_report(row) if row is not None else None

    async def get_report_by_id(
        self, report_id: str, *, project_id: str | None = None
    ) -> LivingReport | None:
        async with self._acquire() as conn:
            if project_id is not None:
                row = await conn.fetchrow(
                    "SELECT * FROM living_reports WHERE report_id=$1 AND project_id=$2",
                    report_id,
                    project_id,
                )
            else:
                row = await conn.fetchrow(
                    "SELECT * FROM living_reports WHERE report_id=$1", report_id
                )
        return _row_to_report(row) if row is not None else None

    async def list_report_versions(self, report_id: str) -> list[ReportVersionSummary]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT report_id, version, changed_block_ids_json, patch_summary_json, "
                "run_id, created_at FROM report_versions WHERE report_id=$1 ORDER BY version ASC",
                report_id,
            )
        return [_row_to_version_summary(r) for r in rows]

    async def get_report_version(self, report_id: str, version: int) -> LivingReport | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """SELECT r.report_id, r.project_id, r.title, r.subject, r.pack_id,
                          r.covered_facets_json, v.version, v.blocks_json, v.created_at AS updated_at
                   FROM report_versions v
                   JOIN living_reports r ON r.report_id = v.report_id
                   WHERE v.report_id=$1 AND v.version=$2""",
                report_id,
                version,
            )
        return (
            _row_to_report(row, blocks_json=str(row["blocks_json"]), version=int(row["version"]))
            if row is not None
            else None
        )
