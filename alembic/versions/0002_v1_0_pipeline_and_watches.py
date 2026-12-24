"""Add v1.0 pipeline and watches tables (`sync_schedules`, `pipeline_runs`, `dlq_records`, `watches`).

Revision ID: 0002_v1_0_pipeline_and_watches
Revises: 0001_v0_3_baseline
Create Date: 2026-12-24 00:00:01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_v1_0_pipeline_and_watches"
down_revision: str | Sequence[str] | None = "0001_v0_3_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "sync_schedules" not in existing:
        op.create_table(
            "sync_schedules",
            sa.Column("schedule_id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("source_id", sa.Text(), nullable=False),
            sa.Column("ingestor_name", sa.Text(), nullable=False),
            sa.Column("cron_expr", sa.Text(), nullable=False),
            sa.Column("config_encrypted", sa.Text(), nullable=False),
            sa.Column("cursor_state_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("last_run_at", sa.Text(), nullable=True),
            sa.Column("next_run_at", sa.Text(), nullable=True),
        )
        op.create_index(
            "idx_sync_schedules_project_source", "sync_schedules", ["project_id", "source_id"]
        )
        op.create_index("idx_sync_schedules_due", "sync_schedules", ["enabled", "next_run_at"])

    if "pipeline_runs" not in existing:
        op.create_table(
            "pipeline_runs",
            sa.Column("run_id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("source_id", sa.Text(), nullable=False),
            sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
            sa.Column("stage", sa.Text(), nullable=False, server_default="queued"),
            sa.Column("bronze_hash", sa.Text(), nullable=True),
            sa.Column("silver_snapshot_path", sa.Text(), nullable=True),
            sa.Column("rows_ingested", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("rows_quarantined", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("quality_checks_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("started_at", sa.Text(), nullable=False),
            sa.Column("completed_at", sa.Text(), nullable=True),
        )
        op.create_index(
            "idx_pipeline_runs_lookup", "pipeline_runs", ["project_id", "source_id", "started_at"]
        )

    if "dlq_records" not in existing:
        op.create_table(
            "dlq_records",
            sa.Column("dlq_id", sa.Text(), primary_key=True),
            sa.Column(
                "pipeline_run_id",
                sa.Text(),
                sa.ForeignKey("pipeline_runs.run_id"),
                nullable=False,
            ),
            sa.Column("source_id", sa.Text(), nullable=False),
            sa.Column("row_index", sa.Integer(), nullable=True),
            sa.Column("raw_payload_json", sa.Text(), nullable=False),
            sa.Column("error_code", sa.Text(), nullable=False),
            sa.Column("error_detail", sa.Text(), nullable=False),
            sa.Column("replayed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.Text(), nullable=False),
        )
        op.create_index("idx_dlq_records_source_replayed", "dlq_records", ["source_id", "replayed"])

    if "watches" not in existing:
        op.create_table(
            "watches",
            sa.Column("watch_id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("semantic_entry_id", sa.Text(), nullable=True),
            sa.Column("decision_id", sa.Text(), nullable=True),
            sa.Column("source_id", sa.Text(), nullable=True),
            sa.Column("cron_expr", sa.Text(), nullable=False),
            sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("last_run_at", sa.Text(), nullable=True),
            sa.Column("next_run_at", sa.Text(), nullable=True),
            sa.Column("last_status", sa.Text(), nullable=True),
            sa.Column("last_result_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("idx_watches_project_enabled", "watches", ["project_id", "enabled"])


def downgrade() -> None:
    op.drop_index("idx_watches_project_enabled", table_name="watches")
    op.drop_table("watches")
    op.drop_index("idx_dlq_records_source_replayed", table_name="dlq_records")
    op.drop_table("dlq_records")
    op.drop_index("idx_pipeline_runs_lookup", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
    op.drop_index("idx_sync_schedules_due", table_name="sync_schedules")
    op.drop_index("idx_sync_schedules_project_source", table_name="sync_schedules")
    op.drop_table("sync_schedules")
