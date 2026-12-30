"""Add v2.1 tables (`report_blueprints`, `report_version_diffs`, `runtime_settings`,
`llm_providers`) and extend `local_users` with per-user budgets, `default_model_id`,
and `preferences_json`.

Revision ID: 0011_v2_1_blueprints_settings_and_users
Revises: 0010_v2_0_harness_skills_and_checkpoints
Create Date: 2026-12-30 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011_v2_1_blueprints_settings_and_users"
down_revision: str | Sequence[str] | None = "0010_v2_0_harness_skills_and_checkpoints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LOCAL_USER_NEW_COLS = (
    "monthly_token_limit",
    "monthly_usd_limit",
    "default_model_id",
    "preferences_json",
)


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
            sa.text(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', :ver)"
            ).bindparams(ver=version)
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    json_type: sa.types.TypeEngine[object] = postgresql.JSONB() if is_pg else sa.Text()  # type: ignore[assignment]
    ts_type: sa.types.TypeEngine[object] = (
        sa.DateTime(timezone=True) if is_pg else sa.Text()  # type: ignore[assignment]
    )
    bool_type: sa.types.TypeEngine[object] = sa.Boolean() if is_pg else sa.Integer()  # type: ignore[assignment]
    bool_true = sa.text("true") if is_pg else sa.text("1")
    empty_list = sa.text("'[]'::jsonb") if is_pg else sa.text("'[]'")
    empty_obj = sa.text("'{}'::jsonb") if is_pg else sa.text("'{}'")
    now_default = sa.text("NOW()") if is_pg else sa.text("(CURRENT_TIMESTAMP)")

    if "report_blueprints" not in existing:
        op.create_table(
            "report_blueprints",
            sa.Column(
                "report_id",
                sa.Text(),
                sa.ForeignKey("living_reports.report_id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "project_id",
                sa.Text(),
                sa.ForeignKey("projects.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("pack_id", sa.Text(), nullable=False, server_default="general"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("max_slots", sa.Integer(), nullable=False, server_default="10"),
            sa.Column("slots_json", json_type, nullable=False),
            sa.Column("evolution_log", json_type, nullable=False, server_default=empty_list),
            sa.Column("updated_at", ts_type, nullable=False, server_default=now_default),
        )
        op.create_index("idx_report_blueprints_project", "report_blueprints", ["project_id"])

    if "report_version_diffs" not in existing:
        op.create_table(
            "report_version_diffs",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column(
                "report_id",
                sa.Text(),
                sa.ForeignKey("living_reports.report_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("from_version", sa.Integer(), nullable=False),
            sa.Column("to_version", sa.Integer(), nullable=False),
            sa.Column("run_id", sa.Text(), nullable=True),
            sa.Column("trigger_reason", sa.Text(), nullable=False, server_default="user_run"),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("block_diffs_json", json_type, nullable=False),
            sa.Column("created_at", ts_type, nullable=False, server_default=now_default),
            sa.UniqueConstraint(
                "report_id",
                "from_version",
                "to_version",
                name="uq_report_version_diffs_range",
            ),
        )

    if "runtime_settings" not in existing:
        op.create_table(
            "runtime_settings",
            sa.Column("scope", sa.Text(), nullable=False),
            sa.Column("category", sa.Text(), nullable=False),
            sa.Column("key", sa.Text(), nullable=False),
            sa.Column("value_json", json_type, nullable=False),
            sa.Column("updated_by", sa.Text(), nullable=True),
            sa.Column("updated_at", ts_type, nullable=False, server_default=now_default),
            sa.PrimaryKeyConstraint("scope", "category", "key"),
        )

    if "llm_providers" not in existing:
        op.create_table(
            "llm_providers",
            sa.Column("provider_id", sa.Text(), primary_key=True),
            sa.Column("display_name", sa.Text(), nullable=False),
            sa.Column("kind", sa.Text(), nullable=False),
            sa.Column("base_url", sa.Text(), nullable=True),
            sa.Column("encrypted_api_key", sa.Text(), nullable=True),
            sa.Column("models_json", json_type, nullable=False, server_default=empty_list),
            sa.Column("enabled", bool_type, nullable=False, server_default=bool_true),
            sa.Column("updated_at", ts_type, nullable=False, server_default=now_default),
        )

    if "local_users" in existing:
        user_cols = {c["name"] for c in inspector.get_columns("local_users")}
        if "monthly_token_limit" not in user_cols:
            op.add_column(
                "local_users",
                sa.Column(
                    "monthly_token_limit",
                    sa.BigInteger() if is_pg else sa.Integer(),
                    nullable=True,
                ),
            )
        if "monthly_usd_limit" not in user_cols:
            op.add_column(
                "local_users",
                sa.Column(
                    "monthly_usd_limit",
                    sa.Float(precision=53) if is_pg else sa.Float(),
                    nullable=True,
                ),
            )
        if "default_model_id" not in user_cols:
            op.add_column("local_users", sa.Column("default_model_id", sa.Text(), nullable=True))
        if "preferences_json" not in user_cols:
            op.add_column(
                "local_users",
                sa.Column(
                    "preferences_json",
                    json_type,
                    nullable=False,
                    server_default=empty_obj,
                ),
            )

    _set_schema_version("13")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    if "local_users" in existing:
        user_cols = {c["name"] for c in inspector.get_columns("local_users")}
        to_drop = [col for col in _LOCAL_USER_NEW_COLS if col in user_cols]
        if to_drop:
            with op.batch_alter_table("local_users") as batch_op:
                for col in to_drop:
                    batch_op.drop_column(col)

    if "llm_providers" in existing:
        op.drop_table("llm_providers")
    if "runtime_settings" in existing:
        op.drop_table("runtime_settings")
    if "report_version_diffs" in existing:
        op.drop_table("report_version_diffs")
    if "report_blueprints" in existing:
        op.drop_index("idx_report_blueprints_project", table_name="report_blueprints")
        op.drop_table("report_blueprints")

    _set_schema_version("12")
