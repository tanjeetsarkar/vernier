"""Drop deprecated `budget_json` column from `runs`.

Revision ID: 0006_drop_run_budget
Revises: 0005_project_memberships_and_secrets
Create Date: 2026-12-24 00:00:05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_drop_run_budget"
down_revision: str | Sequence[str] | None = "0005_project_memberships_and_secrets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("runs")}
    if "budget_json" in cols:
        op.execute(sa.text("ALTER TABLE runs DROP COLUMN budget_json"))
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '8') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '8')"))


def downgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("runs")}
    if "budget_json" not in cols:
        op.execute(sa.text("ALTER TABLE runs ADD COLUMN budget_json TEXT NOT NULL DEFAULT '{}'"))
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '7') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '7')"))
