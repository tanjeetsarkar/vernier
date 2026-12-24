"""Add `project_memberships` and `encrypted_secrets` tables for M5 RBAC and Fernet overrides.

Revision ID: 0005_project_memberships_and_secrets
Revises: 0004_dataset_active_snapshot
Create Date: 2026-12-24 00:00:04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_project_memberships_and_secrets"
down_revision: str | Sequence[str] | None = "0004_dataset_active_snapshot"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "project_memberships" not in existing:
        op.create_table(
            "project_memberships",
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("role", sa.Text(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("project_id", "subject"),
        )
    if "encrypted_secrets" not in existing:
        op.create_table(
            "encrypted_secrets",
            sa.Column("scope", sa.Text(), nullable=False),
            sa.Column("key", sa.Text(), nullable=False),
            sa.Column("ciphertext", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("scope", "key"),
        )


def downgrade() -> None:
    op.drop_table("encrypted_secrets")
    op.drop_table("project_memberships")
