"""Add v1.1 intelligence layer tables (`living_reports`, `report_versions`, `ontology_nodes`,
`ontology_edges`, `thread_memory`, `research_packs`).

Revision ID: 0007_v1_1_intelligence_layer
Revises: 0006_drop_run_budget
Create Date: 2026-12-25 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_v1_1_intelligence_layer"
down_revision: str | Sequence[str] | None = "0006_drop_run_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "living_reports" not in existing:
        op.create_table(
            "living_reports",
            sa.Column("report_id", sa.Text(), primary_key=True),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("subject", sa.Text(), nullable=False),
            sa.Column("pack_id", sa.Text(), nullable=False, server_default="general"),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("covered_facets_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("blocks_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index(
            "idx_living_reports_project", "living_reports", ["project_id", "updated_at"]
        )

    if "report_versions" not in existing:
        op.create_table(
            "report_versions",
            sa.Column(
                "report_id",
                sa.Text(),
                sa.ForeignKey("living_reports.report_id"),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("changed_block_ids_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("blocks_json", sa.Text(), nullable=False),
            sa.Column("patch_summary_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("run_id", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("report_id", "version"),
        )

    if "ontology_nodes" not in existing:
        op.create_table(
            "ontology_nodes",
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("node_id", sa.Text(), nullable=False),
            sa.Column("canonical_key", sa.Text(), nullable=False),
            sa.Column("label", sa.Text(), nullable=False),
            sa.Column("entity_type", sa.Text(), nullable=False),
            sa.Column("aliases_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("source_ids_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("report_block_ids_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("mention_count", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("project_id", "node_id"),
        )
        op.create_index(
            "idx_ontology_nodes_project_type", "ontology_nodes", ["project_id", "entity_type"]
        )
        op.create_index("idx_ontology_nodes_canonical_key", "ontology_nodes", ["canonical_key"])

    if "ontology_edges" not in existing:
        op.create_table(
            "ontology_edges",
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("edge_id", sa.Text(), nullable=False),
            sa.Column("source_node_id", sa.Text(), nullable=False),
            sa.Column("target_node_id", sa.Text(), nullable=False),
            sa.Column("relation", sa.Text(), nullable=False),
            sa.Column("evidence_quote", sa.Text(), nullable=False, server_default=""),
            sa.Column("source_id", sa.Text(), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="0.85"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("project_id", "edge_id"),
            sa.ForeignKeyConstraint(
                ["project_id", "source_node_id"],
                ["ontology_nodes.project_id", "ontology_nodes.node_id"],
            ),
            sa.ForeignKeyConstraint(
                ["project_id", "target_node_id"],
                ["ontology_nodes.project_id", "ontology_nodes.node_id"],
            ),
        )
        op.create_index(
            "idx_ontology_edges_source", "ontology_edges", ["project_id", "source_node_id"]
        )
        op.create_index(
            "idx_ontology_edges_target", "ontology_edges", ["project_id", "target_node_id"]
        )

    if "thread_memory" not in existing:
        op.create_table(
            "thread_memory",
            sa.Column(
                "thread_id",
                sa.Text(),
                sa.ForeignKey("threads.id"),
                primary_key=True,
            ),
            sa.Column("project_id", sa.Text(), sa.ForeignKey("projects.id"), nullable=False),
            sa.Column("rolling_summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("summarized_up_to_turn", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("idx_thread_memory_project", "thread_memory", ["project_id"])

    if "research_packs" not in existing:
        op.create_table(
            "research_packs",
            sa.Column("pack_id", sa.Text(), primary_key=True),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("trigger_keywords_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("default_facets_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("entity_types_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("relation_types_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("suggested_transforms_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("is_builtin", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '9') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '9')"))


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "report_versions" in existing:
        op.drop_table("report_versions")
    if "living_reports" in existing:
        op.drop_index("idx_living_reports_project", table_name="living_reports")
        op.drop_table("living_reports")
    if "ontology_edges" in existing:
        op.drop_index("idx_ontology_edges_target", table_name="ontology_edges")
        op.drop_index("idx_ontology_edges_source", table_name="ontology_edges")
        op.drop_table("ontology_edges")
    if "ontology_nodes" in existing:
        op.drop_index("idx_ontology_nodes_canonical_key", table_name="ontology_nodes")
        op.drop_index("idx_ontology_nodes_project_type", table_name="ontology_nodes")
        op.drop_table("ontology_nodes")
    if "thread_memory" in existing:
        op.drop_index("idx_thread_memory_project", table_name="thread_memory")
        op.drop_table("thread_memory")
    if "research_packs" in existing:
        op.drop_table("research_packs")
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                "INSERT INTO meta(key, value) VALUES ('schema_version', '8') "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
    else:
        op.execute(sa.text("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '8')"))
