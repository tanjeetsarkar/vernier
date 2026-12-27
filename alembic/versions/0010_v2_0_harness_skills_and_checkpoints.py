"""Add v2.0 tables (`plugins`, `skills`, `agent_memory`, `run_checkpoints`, `batch_jobs`,
`batch_job_items`) and enable `pgvector` extension on PostgreSQL.

Revision ID: 0010_v2_0_harness_skills_and_checkpoints
Revises: 0009_v1_2_admin_users_and_budgets
Create Date: 2026-12-27 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0010_v2_0_harness_skills_and_checkpoints"
down_revision: str | Sequence[str] | None = "0009_v1_2_admin_users_and_budgets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _set_schema_version(version: str) -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', :ver) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ).bindparams(ver=version)
        )
    else:
        op.execute(
            sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', :ver)").bindparams(
                ver=version
            )
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    existing = set(sa.inspect(bind).get_table_names())

    if is_pg:
        op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))

    json_type: sa.types.TypeEngine[object] = postgresql.JSONB() if is_pg else sa.Text()  # type: ignore[assignment]
    ts_type: sa.types.TypeEngine[object] = (
        sa.DateTime(timezone=True) if is_pg else sa.Text()  # type: ignore[assignment]
    )
    bool_type: sa.types.TypeEngine[object] = sa.Boolean() if is_pg else sa.Integer()  # type: ignore[assignment]
    bool_false = sa.text("false") if is_pg else sa.text("0")

    if "plugins" not in existing:
        op.create_table(
            "plugins",
            sa.Column("plugin_id", sa.Text(), primary_key=True),
            sa.Column("display_name", sa.Text(), nullable=False),
            sa.Column("source_type", sa.Text(), nullable=False),
            sa.Column("source_uri", sa.Text(), nullable=True),
            sa.Column("active_version", sa.Text(), nullable=False),
            sa.Column("active_sha256", sa.Text(), nullable=False),
            sa.Column("trust_tier", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
            sa.Column("scope", sa.Text(), nullable=False, server_default="project"),
            sa.Column("project_id", sa.Text(), nullable=True),
            sa.Column("manifest_json", json_type, nullable=False),
            sa.Column("approved_by", sa.Text(), nullable=True),
            sa.Column("approved_at", ts_type, nullable=True),
            sa.Column("created_at", ts_type, nullable=False),
            sa.Column("updated_at", ts_type, nullable=False),
        )

    if "skills" not in existing:
        op.create_table(
            "skills",
            sa.Column("skill_id", sa.Text(), primary_key=True),
            sa.Column(
                "plugin_id",
                sa.Text(),
                sa.ForeignKey("plugins.plugin_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("version", sa.Text(), nullable=False),
            sa.Column("bundle_sha256", sa.Text(), nullable=False),
            sa.Column(
                "allowed_tools_json",
                json_type,
                nullable=False,
                server_default=sa.text("'[]'::jsonb") if is_pg else sa.text("'[]'"),
            ),
            sa.Column("has_scripts", bool_type, nullable=False, server_default=bool_false),
            sa.Column("has_hooks", bool_type, nullable=False, server_default=bool_false),
            sa.Column("origin", sa.Text(), nullable=False, server_default="installed"),
            sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
            sa.Column("scope", sa.Text(), nullable=False, server_default="project"),
            sa.Column("project_id", sa.Text(), nullable=True),
            sa.Column("skill_md", sa.Text(), nullable=False),
            sa.Column(
                "resources_json",
                json_type,
                nullable=False,
                server_default=sa.text("'[]'::jsonb") if is_pg else sa.text("'[]'"),
            ),
            sa.Column("created_at", ts_type, nullable=False),
            sa.Column("updated_at", ts_type, nullable=False),
        )
        op.create_index("idx_skills_active_scope", "skills", ["status", "scope", "project_id"])

    if "agent_memory" not in existing:
        op.create_table(
            "agent_memory",
            sa.Column("memory_id", sa.Text(), primary_key=True),
            sa.Column("scope", sa.Text(), nullable=False),
            sa.Column("owner_id", sa.Text(), nullable=False),
            sa.Column("content", sa.Text(), nullable=False, server_default=""),
            sa.Column("char_limit", sa.Integer(), nullable=False, server_default="2500"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("updated_by", sa.Text(), nullable=False),
            sa.Column("updated_at", ts_type, nullable=False),
            sa.UniqueConstraint("scope", "owner_id", name="uq_agent_memory_scope_owner"),
        )

    if "run_checkpoints" not in existing:
        op.create_table(
            "run_checkpoints",
            sa.Column("run_id", sa.Text(), nullable=False),
            sa.Column("step_index", sa.Integer(), nullable=False),
            sa.Column("state", sa.Text(), nullable=False),
            sa.Column("bundle_pins_json", json_type, nullable=False),
            sa.Column("frozen_memory_json", json_type, nullable=False),
            sa.Column("messages_json", json_type, nullable=False),
            sa.Column("observed_ids_json", json_type, nullable=False),
            sa.Column("observed_urls_json", json_type, nullable=False),
            sa.Column("steps_used", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("tokens_used", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("active_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", ts_type, nullable=False),
            sa.PrimaryKeyConstraint("run_id", "step_index"),
        )

    if "batch_jobs" not in existing:
        op.create_table(
            "batch_jobs",
            sa.Column("batch_id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column("job_type", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
            sa.Column("total_items", sa.Integer(), nullable=False),
            sa.Column("completed_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_in_flight", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
            sa.Column("created_at", ts_type, nullable=False),
            sa.Column("updated_at", ts_type, nullable=False),
        )

    if "batch_job_items" not in existing:
        op.create_table(
            "batch_job_items",
            sa.Column("item_id", sa.Text(), primary_key=True),
            sa.Column(
                "batch_id",
                sa.Text(),
                sa.ForeignKey("batch_jobs.batch_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("item_index", sa.Integer(), nullable=False),
            sa.Column("payload_json", json_type, nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_retries", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("run_id", sa.Text(), nullable=True),
            sa.Column("result_json", json_type, nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("updated_at", ts_type, nullable=False),
        )
        op.create_index("idx_batch_items_status", "batch_job_items", ["batch_id", "status"])

    _set_schema_version("12")


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "batch_job_items" in existing:
        op.drop_index("idx_batch_items_status", table_name="batch_job_items")
        op.drop_table("batch_job_items")
    if "batch_jobs" in existing:
        op.drop_table("batch_jobs")
    if "run_checkpoints" in existing:
        op.drop_table("run_checkpoints")
    if "agent_memory" in existing:
        op.drop_table("agent_memory")
    if "skills" in existing:
        op.drop_index("idx_skills_active_scope", table_name="skills")
        op.drop_table("skills")
    if "plugins" in existing:
        op.drop_table("plugins")
    _set_schema_version("11")
