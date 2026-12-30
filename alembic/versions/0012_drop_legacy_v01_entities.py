"""Drop dead legacy v0.1 global graph tables (`edges`, `entities`).

Superseded by `ontology_nodes`/`ontology_edges` (Living Brief Connections graph) and
`canonical_entities`/`entity_links` (manual Investigation Canvas). Zero callers existed outside
unused store mixin methods.

Revision ID: 0012_drop_legacy_v01_entities
Revises: 0011_v2_1_blueprints_settings_and_users
Create Date: 2026-12-30 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_drop_legacy_v01_entities"
down_revision: str | Sequence[str] | None = "0011_v2_1_blueprints_settings_and_users"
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
            sa.text(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', :ver)"
            ).bindparams(ver=version)
        )


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    # Drop FK child `edges` before `entities`.
    if "edges" in existing:
        op.drop_table("edges")
    if "entities" in existing:
        op.drop_table("entities")
    _set_schema_version("14")


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    if "entities" not in existing:
        op.create_table(
            "entities",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("entity_type", sa.Text(), nullable=False),
            sa.Column("aliases_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("source_doc_ids_json", sa.Text(), nullable=False, server_default="[]"),
        )
    if "edges" not in existing:
        op.create_table(
            "edges",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column(
                "source_entity_id",
                sa.Text(),
                sa.ForeignKey("entities.id"),
                nullable=False,
            ),
            sa.Column(
                "target_entity_id",
                sa.Text(),
                sa.ForeignKey("entities.id"),
                nullable=False,
            ),
            sa.Column("relation", sa.Text(), nullable=False),
            sa.Column(
                "evidence_doc_id",
                sa.Text(),
                sa.ForeignKey("documents.id"),
                nullable=False,
            ),
            sa.Column("confidence", sa.Float(), nullable=False),
        )
    _set_schema_version("13")
