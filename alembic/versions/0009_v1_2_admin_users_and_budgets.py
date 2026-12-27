"""Add v1.2 admin user accounts (`local_users`) and per-project token budgets
(`projects.monthly_token_budget`).

Revision ID: 0009_v1_2_admin_users_and_budgets
Revises: 0008_v1_2_session_and_governance
Create Date: 2026-12-26 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_v1_2_admin_users_and_budgets"
down_revision: str | Sequence[str] | None = "0008_v1_2_session_and_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())
    project_cols = {c["name"] for c in inspector.get_columns("projects")}

    if "monthly_token_budget" not in project_cols:
        op.add_column("projects", sa.Column("monthly_token_budget", sa.Integer(), nullable=True))

    if "local_users" not in existing_tables:
        op.create_table(
            "local_users",
            sa.Column("user_id", sa.Text(), primary_key=True),
            sa.Column("email", sa.Text(), nullable=False, unique=True),
            sa.Column("password_hash", sa.Text(), nullable=False),
            sa.Column("role", sa.Text(), nullable=False),
            sa.Column("disabled", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '11') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '11')"))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())

    if "local_users" in existing_tables:
        op.drop_table("local_users")

    project_cols = {c["name"] for c in inspector.get_columns("projects")}
    if "monthly_token_budget" in project_cols:
        with op.batch_alter_table("projects") as batch_op:
            batch_op.drop_column("monthly_token_budget")

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '10') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '10')"))
