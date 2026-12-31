"""PostgreSQL persistence for versioned `living_reports`, `report_blueprints`, and `report_version_diffs`."""

from __future__ import annotations

import json
from typing import Any, Literal

import asyncpg

from omni_bi.reports.models import LivingReport, ReportBlock, ReportVersionSummary
from omni_bi.store.postgres_base import PostgresBase, iso_utc, parse_dt_req, pg_require_project
from vernier_contracts.reports_v2 import BlockDiff, ReportBlueprint, ReportVersionDiff, SectionSlot


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return raw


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


def _row_to_blueprint(row: asyncpg.Record, *, title: str = "Living Brief") -> ReportBlueprint:
    raw_slots = _parse_json(row["slots_json"], [])
    raw_log = _parse_json(row["evolution_log"], [])
    return ReportBlueprint(
        report_id=str(row["report_id"]),
        project_id=str(row["project_id"]),
        title=title,
        pack_id=str(row["pack_id"]),
        version=int(row["version"]),
        max_slots=int(row["max_slots"]),
        slots=[SectionSlot.model_validate(s) for s in raw_slots],
        evolution_log=list(raw_log),
        updated_at=parse_dt_req(row["updated_at"]),
    )


def _row_to_diff(row: asyncpg.Record) -> ReportVersionDiff:
    raw_diffs = _parse_json(row["block_diffs_json"], [])
    return ReportVersionDiff(
        id=str(row["id"]),
        report_id=str(row["report_id"]),
        from_version=int(row["from_version"]),
        to_version=int(row["to_version"]),
        run_id=str(row["run_id"]) if row["run_id"] is not None else None,
        trigger_reason=row["trigger_reason"],
        summary=str(row["summary"]),
        block_diffs=[BlockDiff.model_validate(d) for d in raw_diffs],
        created_at=parse_dt_req(row["created_at"]),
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

    async def get_report_blueprint(self, project_id: str) -> ReportBlueprint | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """SELECT b.*, r.title AS report_title
                   FROM report_blueprints b
                   JOIN living_reports r ON r.report_id = b.report_id
                   WHERE b.project_id=$1
                   ORDER BY b.updated_at DESC, b.report_id DESC LIMIT 1""",
                project_id,
            )
        return (
            _row_to_blueprint(row, title=str(row["report_title"] or "Living Brief"))
            if row is not None
            else None
        )

    async def save_report_blueprint(self, blueprint: ReportBlueprint) -> ReportBlueprint:
        slots_json = json.dumps([s.model_dump(mode="json") for s in blueprint.slots])
        log_json = json.dumps(blueprint.evolution_log)
        async with self._acquire() as conn:
            await conn.execute(
                """INSERT INTO report_blueprints (
                    report_id, project_id, pack_id, version, max_slots,
                    slots_json, evolution_log, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb,$8)
                ON CONFLICT(report_id) DO UPDATE SET
                    pack_id=EXCLUDED.pack_id,
                    version=EXCLUDED.version,
                    max_slots=EXCLUDED.max_slots,
                    slots_json=EXCLUDED.slots_json,
                    evolution_log=EXCLUDED.evolution_log,
                    updated_at=EXCLUDED.updated_at""",
                blueprint.report_id,
                blueprint.project_id,
                blueprint.pack_id,
                blueprint.version,
                blueprint.max_slots,
                slots_json,
                log_json,
                blueprint.updated_at,
            )
        return blueprint

    async def save_report_with_blueprint_and_diff(
        self,
        report: LivingReport,
        blueprint: ReportBlueprint,
        diff: ReportVersionDiff | None = None,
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
        slots_json = json.dumps([s.model_dump(mode="json") for s in blueprint.slots])
        log_json = json.dumps(blueprint.evolution_log)

        async with self._tx() as conn:
            await pg_require_project(conn, report.project_id)
            if changed:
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
            await conn.execute(
                """INSERT INTO report_blueprints (
                    report_id, project_id, pack_id, version, max_slots,
                    slots_json, evolution_log, updated_at
                ) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb,$8)
                ON CONFLICT(report_id) DO UPDATE SET
                    pack_id=EXCLUDED.pack_id,
                    version=EXCLUDED.version,
                    max_slots=EXCLUDED.max_slots,
                    slots_json=EXCLUDED.slots_json,
                    evolution_log=EXCLUDED.evolution_log,
                    updated_at=EXCLUDED.updated_at""",
                blueprint.report_id,
                blueprint.project_id,
                blueprint.pack_id,
                blueprint.version,
                blueprint.max_slots,
                slots_json,
                log_json,
                blueprint.updated_at,
            )
            if diff is not None and diff.block_diffs:
                diff_id = diff.id
                diff_summary = diff.summary
                diff_blocks = list(diff.block_diffs)
                if not changed and diff.from_version == diff.to_version:
                    existing_diff_row = await conn.fetchrow(
                        "SELECT id, block_diffs_json FROM report_version_diffs "
                        "WHERE report_id=$1 AND from_version=$2 AND to_version=$3 FOR UPDATE",
                        diff.report_id,
                        diff.from_version,
                        diff.to_version,
                    )
                    if existing_diff_row is not None:
                        from omni_bi.reports.diff_engine import merge_locked_suggestion_diffs

                        prior_raw = _parse_json(existing_diff_row["block_diffs_json"], [])
                        prior_blocks = [BlockDiff.model_validate(x) for x in prior_raw]
                        diff_blocks, diff_summary = merge_locked_suggestion_diffs(
                            prior_blocks, diff_blocks
                        )
                        diff_id = str(existing_diff_row["id"])
                await conn.execute(
                    """INSERT INTO report_version_diffs (
                        id, report_id, from_version, to_version, run_id,
                        trigger_reason, summary, block_diffs_json, created_at
                    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
                    ON CONFLICT(report_id, from_version, to_version) DO UPDATE SET
                        id=EXCLUDED.id,
                        run_id=EXCLUDED.run_id,
                        trigger_reason=EXCLUDED.trigger_reason,
                        summary=EXCLUDED.summary,
                        block_diffs_json=EXCLUDED.block_diffs_json,
                        created_at=EXCLUDED.created_at""",
                    diff_id,
                    diff.report_id,
                    diff.from_version,
                    diff.to_version,
                    diff.run_id,
                    diff.trigger_reason,
                    diff_summary,
                    json.dumps([d.model_dump(mode="json") for d in diff_blocks]),
                    diff.created_at,
                )
        return report

    async def get_report_version_diff(
        self, report_id: str, from_version: int, to_version: int
    ) -> ReportVersionDiff | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM report_version_diffs "
                "WHERE report_id=$1 AND from_version=$2 AND to_version=$3",
                report_id,
                from_version,
                to_version,
            )
        return _row_to_diff(row) if row is not None else None

    async def get_report_version_diff_by_id(
        self, diff_id: str, *, project_id: str
    ) -> ReportVersionDiff | None:
        async with self._acquire() as conn:
            row = await conn.fetchrow(
                """SELECT d.* FROM report_version_diffs d
                   JOIN living_reports r ON r.report_id = d.report_id
                   WHERE d.id=$1 AND r.project_id=$2""",
                diff_id,
                project_id,
            )
        return _row_to_diff(row) if row is not None else None

    async def list_report_version_diffs(
        self, report_id: str, *, limit: int = 30
    ) -> list[ReportVersionDiff]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM report_version_diffs WHERE report_id=$1 "
                "ORDER BY to_version DESC, created_at DESC LIMIT $2",
                report_id,
                limit,
            )
        return [_row_to_diff(r) for r in rows]

    async def update_diff_suggestion_status(
        self, diff_id: str, slot_id: str, status: Literal["applied", "dismissed"]
    ) -> ReportVersionDiff | None:
        async with self._tx() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM report_version_diffs WHERE id=$1 FOR UPDATE", diff_id
            )
            if row is None:
                return None
            diff = _row_to_diff(row)
            updated_blocks: list[BlockDiff] = []
            matched = False
            for blk in diff.block_diffs:
                if (
                    blk.slot_id == slot_id
                    and blk.change_type == "locked_suggestion"
                    and blk.status == "pending"
                ):
                    updated_blocks.append(blk.model_copy(update={"status": status}))
                    matched = True
                else:
                    updated_blocks.append(blk)
            if not matched:
                return None
            await conn.execute(
                "UPDATE report_version_diffs SET block_diffs_json=$1::jsonb WHERE id=$2",
                json.dumps([d.model_dump(mode="json") for d in updated_blocks]),
                diff_id,
            )
            return diff.model_copy(update={"block_diffs": updated_blocks})
