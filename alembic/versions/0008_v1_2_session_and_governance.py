"""Add v1.2 project session columns (`last_active_thread_id`, `last_stage_mode`) and governance
tables (`audit_events`, `usage_telemetry`).

Revision ID: 0008_v1_2_session_and_governance
Revises: 0007_v1_1_intelligence_layer
Create Date: 2026-12-26 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_v1_2_session_and_governance"
down_revision: str | Sequence[str] | None = "0007_v1_1_intelligence_layer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())
    project_cols = {c["name"] for c in inspector.get_columns("projects")}

    if "last_active_thread_id" not in project_cols:
        op.add_column("projects", sa.Column("last_active_thread_id", sa.Text(), nullable=True))
    if "last_stage_mode" not in project_cols:
        op.add_column(
            "projects",
            sa.Column("last_stage_mode", sa.Text(), nullable=False, server_default="report"),
        )

    if "audit_events" not in existing_tables:
        op.create_table(
            "audit_events",
            sa.Column("event_id", sa.Text(), primary_key=True),
            sa.Column("timestamp", sa.Text(), nullable=False),
            sa.Column("actor_id", sa.Text(), nullable=False, server_default="system"),
            sa.Column("actor_role", sa.Text(), nullable=False, server_default="system"),
            sa.Column("action", sa.Text(), nullable=False),
            sa.Column("target_type", sa.Text(), nullable=False, server_default=""),
            sa.Column("target_id", sa.Text(), nullable=True),
            sa.Column("project_id", sa.Text(), nullable=True),
            sa.Column("outcome", sa.Text(), nullable=False, server_default="ok"),
            sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
        )
        op.create_index("idx_audit_events_timestamp", "audit_events", ["timestamp"])
        op.create_index("idx_audit_events_action", "audit_events", ["action", "timestamp"])
        op.create_index("idx_audit_events_actor", "audit_events", ["actor_id", "timestamp"])

    if "usage_telemetry" not in existing_tables:
        op.create_table(
            "usage_telemetry",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("timestamp", sa.Text(), nullable=False),
            sa.Column("month", sa.Text(), nullable=False),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=True),
            sa.Column("user_id", sa.Text(), nullable=False, server_default="local"),
            sa.Column("run_id", sa.Text(), nullable=True),
            sa.Column("event_kind", sa.Text(), nullable=False, server_default="llm"),
            sa.Column("model", sa.Text(), nullable=True),
            sa.Column("tier", sa.Text(), nullable=True),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        )
        op.create_index(
            "idx_usage_telemetry_project_month", "usage_telemetry", ["project_id", "month"]
        )
        op.create_index("idx_usage_telemetry_user_month", "usage_telemetry", ["user_id", "month"])
        op.create_index("idx_usage_telemetry_timestamp", "usage_telemetry", ["timestamp"])

    op.execute(
        sa.text(
            """UPDATE projects
            SET last_active_thread_id = (
                SELECT t.id FROM threads t
                WHERE t.project_id = projects.id
                ORDER BY t.updated_at DESC, t.id DESC
                LIMIT 1
            )
            WHERE last_active_thread_id IS NULL"""
        )
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '10') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '10')"))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())

    if "usage_telemetry" in existing_tables:
        op.drop_index("idx_usage_telemetry_timestamp", table_name="usage_telemetry")
        op.drop_index("idx_usage_telemetry_user_month", table_name="usage_telemetry")
        op.drop_index("idx_usage_telemetry_project_month", table_name="usage_telemetry")
        op.drop_table("usage_telemetry")

    if "audit_events" in existing_tables:
        op.drop_index("idx_audit_events_actor", table_name="audit_events")
        op.drop_index("idx_audit_events_action", table_name="audit_events")
        op.drop_index("idx_audit_events_timestamp", table_name="audit_events")
        op.drop_table("audit_events")

    project_cols = {c["name"] for c in inspector.get_columns("projects")}
    cols_to_drop = [c for c in ("last_stage_mode", "last_active_thread_id") if c in project_cols]
    if cols_to_drop:
        with op.batch_alter_table("projects") as batch_op:
            for col in cols_to_drop:
                batch_op.drop_column(col)

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '9') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '9')"))
