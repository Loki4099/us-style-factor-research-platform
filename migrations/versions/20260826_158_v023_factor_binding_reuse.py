"""Allow immutable v0.23 Factor artifacts to be reused by frequency Graphs.

Revision ID: 20260826_158_v023_factor_reuse
Revises: 20260826_157_v023_native_graph
"""

from alembic import op

revision = "20260826_158_v023_factor_reuse"
down_revision = "20260826_157_v023_native_graph"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
          unique_constraint_name text;
        BEGIN
          SELECT constraint_record.conname
            INTO unique_constraint_name
            FROM pg_constraint constraint_record
            JOIN pg_class relation_record
              ON relation_record.oid=constraint_record.conrelid
            JOIN pg_namespace namespace_record
              ON namespace_record.oid=relation_record.relnamespace
           WHERE namespace_record.nspname='workspace'
             AND relation_record.relname='v023_graph_factor_materialization_binding'
             AND constraint_record.contype='u'
             AND (
               SELECT array_agg(attribute_record.attname ORDER BY key_record.ordinality)
                 FROM unnest(constraint_record.conkey) WITH ORDINALITY
                        AS key_record(attribute_number,ordinality)
                 JOIN pg_attribute attribute_record
                   ON attribute_record.attrelid=constraint_record.conrelid
                  AND attribute_record.attnum=key_record.attribute_number
             )=ARRAY['factor_materialization_artifact_id']::name[];
          IF unique_constraint_name IS NOT NULL THEN
            EXECUTE format(
              'ALTER TABLE workspace.v023_graph_factor_materialization_binding '
              'DROP CONSTRAINT %I',
              unique_constraint_name
            );
          END IF;
        END $$;

        CREATE INDEX IF NOT EXISTS ix_v023_graph_factor_binding_artifact
          ON workspace.v023_graph_factor_materialization_binding (
            factor_materialization_artifact_id
          );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1
              FROM workspace.v023_graph_factor_materialization_binding
             GROUP BY factor_materialization_artifact_id
            HAVING count(*) > 1
          ) THEN
            RAISE EXCEPTION
              'Cannot restore one-Graph-per-Factor-artifact uniqueness after reuse';
          END IF;
        END $$;
        DROP INDEX IF EXISTS workspace.ix_v023_graph_factor_binding_artifact;
        ALTER TABLE workspace.v023_graph_factor_materialization_binding
          ADD CONSTRAINT uq_v023_graph_factor_binding_artifact
          UNIQUE (factor_materialization_artifact_id);
        """
    )
