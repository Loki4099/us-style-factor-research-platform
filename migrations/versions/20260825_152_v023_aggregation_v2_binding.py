"""Bind compiled Aggregation v2 members to Graph instances.

Revision ID: 20260825_152_v023_agg_v2_bind
Revises: 20260825_151_v023_graph_factor
"""

from alembic import op

revision = "20260825_152_v023_agg_v2_bind"
down_revision = "20260825_151_v023_graph_factor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE workspace.v023_compiled_aggregation_v2_binding (
          compiled_aggregation_v2_binding_id uuid PRIMARY KEY,
          compiled_research_graph_id uuid NOT NULL,
          compiled_aggregation_instance_id uuid NOT NULL,
          member_ordinal integer NOT NULL CHECK (member_ordinal >= 0),
          compiled_aggregation_v2_artifact_id uuid NOT NULL
            REFERENCES lineage.artifact,
          aggregation_fingerprint varchar(64) NOT NULL
            CHECK (aggregation_fingerprint ~ '^[0-9a-f]{64}$'),
          feature_selection_fingerprint varchar(64) NOT NULL
            CHECK (feature_selection_fingerprint ~ '^[0-9a-f]{64}$'),
          ordered_definition_count integer NOT NULL
            CHECK (ordered_definition_count BETWEEN 1 AND 256),
          created_at timestamptz NOT NULL DEFAULT now(),
          FOREIGN KEY (
            compiled_aggregation_instance_id,compiled_research_graph_id
          ) REFERENCES workspace.compiled_aggregation_instance (
            compiled_aggregation_instance_id,compiled_research_graph_id
          ),
          UNIQUE (compiled_aggregation_instance_id,member_ordinal)
        );
        CREATE INDEX ix_v023_compiled_aggregation_v2_graph
          ON workspace.v023_compiled_aggregation_v2_binding (
            compiled_research_graph_id,compiled_aggregation_instance_id,member_ordinal
          );
        CREATE TRIGGER trg_v023_compiled_aggregation_v2_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_compiled_aggregation_v2_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    raise RuntimeError("v0.23 Aggregation v2 bindings are append-only and cannot be downgraded")
