"""Bind v0.23 Signal materializations to Graphs and Suite plans.

Revision ID: 20260825_150_v023_graph_signal
Revises: 20260824_149_v023_cohort_perf
"""

from alembic import op

revision = "20260825_150_v023_graph_signal"
down_revision = "20260824_149_v023_cohort_perf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE workspace.v023_graph_signal_materialization_binding (
          graph_signal_materialization_binding_id uuid PRIMARY KEY,
          compiled_research_graph_id uuid NOT NULL
            REFERENCES workspace.compiled_research_graph,
          signal_materialization_artifact_id uuid NOT NULL UNIQUE
            REFERENCES lineage.artifact,
          factor_materialization_artifact_id uuid NOT NULL
            REFERENCES lineage.artifact,
          cache_key varchar(64) NOT NULL CHECK (cache_key ~ '^[0-9a-f]{64}$'),
          requested_start date NOT NULL,
          effective_start date NOT NULL,
          evaluation_end date NOT NULL,
          signal_count integer NOT NULL CHECK (signal_count > 0),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (compiled_research_graph_id,cache_key),
          CHECK (requested_start <= effective_start AND effective_start <= evaluation_end)
        );
        CREATE INDEX ix_v023_graph_signal_binding_range
          ON workspace.v023_graph_signal_materialization_binding (
            compiled_research_graph_id,requested_start,evaluation_end
          );
        CREATE TRIGGER trg_v023_graph_signal_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_graph_signal_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();

        ALTER TABLE experiment.v022_suite_runtime_plan
          ADD COLUMN v023_signal_materialization_artifact_id uuid NULL
            REFERENCES lineage.artifact;
        """
    )


def downgrade() -> None:
    raise RuntimeError("v0.23 Graph Signal binding is append-only and cannot be downgraded")
