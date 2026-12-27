"""Add `active_snapshot_path` column to `datasets` for immutable Silver Parquet snapshots.

Revision ID: 0004_dataset_active_snapshot
Revises: 0003_worker_jobs
Create Date: 2026-12-24 00:00:03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_dataset_active_snapshot"
down_revision: str | Sequence[str] | None = "0003_worker_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("datasets")}
    if "active_snapshot_path" not in cols:
        op.add_column("datasets", sa.Column("active_snapshot_path", sa.Text(), nullable=True))
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '7') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '7')"))


def downgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("datasets")}
    if "active_snapshot_path" in cols:
        with op.batch_alter_table("datasets") as batch_op:
            batch_op.drop_column("active_snapshot_path")
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '6') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '6')"))
