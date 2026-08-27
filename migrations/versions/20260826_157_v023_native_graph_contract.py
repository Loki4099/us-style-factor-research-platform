# ruff: noqa: E501
"""Allow native v0.23 graphs to omit retired legacy occurrences.

Revision ID: 20260826_157_v023_native_graph
Revises: 20260825_156_v023_plan_lineage
"""

from alembic import op

revision = "20260826_157_v023_native_graph"
down_revision = "20260825_156_v023_plan_lineage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE constraint_name text;
        BEGIN
          SELECT check_constraint.conname INTO constraint_name
            FROM pg_constraint check_constraint
            JOIN pg_class relation ON relation.oid=check_constraint.conrelid
            JOIN pg_namespace namespace ON namespace.oid=relation.relnamespace
           WHERE namespace.nspname='workspace'
             AND relation.relname='compiled_research_graph'
             AND check_constraint.contype='c'
             AND pg_get_constraintdef(check_constraint.oid)
                   LIKE '%occurrence_count >= 1%';
          IF constraint_name IS NOT NULL THEN
            EXECUTE format(
              'ALTER TABLE workspace.compiled_research_graph DROP CONSTRAINT %I',
              constraint_name
            );
          END IF;
        END $$;

        ALTER TABLE workspace.compiled_research_graph
          ADD CONSTRAINT ck_compiled_graph_occurrence_contract CHECK (
            occurrence_count >= 1 OR (
              occurrence_count = 0
              AND jsonb_typeof(normalized_graph->'v023_feature_selection')='object'
              AND jsonb_typeof(
                    normalized_graph->'v023_feature_selection'->'ordered_definition_ids'
                  )='array'
              AND jsonb_array_length(
                    normalized_graph->'v023_feature_selection'->'ordered_definition_ids'
                  ) >= 1
              AND COALESCE(jsonb_array_length(normalized_graph->'occurrences'), 0)=0
            )
          );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM workspace.compiled_research_graph WHERE occurrence_count=0
          ) THEN
            RAISE EXCEPTION
              'Cannot restore the legacy occurrence constraint while native v0.23 graphs exist';
          END IF;
        END $$;
        ALTER TABLE workspace.compiled_research_graph
          DROP CONSTRAINT ck_compiled_graph_occurrence_contract;
        ALTER TABLE workspace.compiled_research_graph
          ADD CONSTRAINT ck_compiled_graph_occurrence_count CHECK (occurrence_count >= 1);
        """
    )
