"""Allow fenced Research purge to remove obsolete Aggregation cache rows.

Revision ID: 20260831_196_purge_cache_guard
Revises: 20260831_195_suite_mat_pin
"""

from alembic import op

revision = "20260831_196_purge_cache_guard"
down_revision = "20260831_195_suite_mat_pin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION aggregation.protect_v022_aggregation_cache_identity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' OR
              NEW.execution_fingerprint IS DISTINCT FROM OLD.execution_fingerprint OR
              NEW.aggregation_run_id IS DISTINCT FROM OLD.aggregation_run_id OR
              NEW.eligibility_checked_at IS DISTINCT FROM OLD.eligibility_checked_at OR
              NOT (
                OLD.cache_state='eligible' AND NEW.cache_state='invalidated' AND
                  jsonb_typeof(NEW.invalidation_reason)='object' AND
                  NEW.invalidation_reason<>'{}'::jsonb OR
                OLD.cache_state='eligible' AND NEW.cache_state='evicted' AND
                  NEW.invalidation_reason IS NULL OR
                OLD.cache_state='invalidated' AND NEW.cache_state='evicted' AND
                  NEW.invalidation_reason IS NOT DISTINCT FROM OLD.invalidation_reason
              ) THEN
            RAISE EXCEPTION
              'Aggregation Cache identity is immutable or state transition is invalid';
          END IF;
          RETURN NEW;
        END $$
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION aggregation.protect_v022_aggregation_cache_identity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' OR
              NEW.execution_fingerprint IS DISTINCT FROM OLD.execution_fingerprint OR
              NEW.aggregation_run_id IS DISTINCT FROM OLD.aggregation_run_id OR
              NEW.eligibility_checked_at IS DISTINCT FROM OLD.eligibility_checked_at OR
              NOT (
                OLD.cache_state='eligible' AND NEW.cache_state='invalidated' AND
                  jsonb_typeof(NEW.invalidation_reason)='object' AND
                  NEW.invalidation_reason<>'{}'::jsonb OR
                OLD.cache_state='eligible' AND NEW.cache_state='evicted' AND
                  NEW.invalidation_reason IS NULL OR
                OLD.cache_state='invalidated' AND NEW.cache_state='evicted' AND
                  NEW.invalidation_reason IS NOT DISTINCT FROM OLD.invalidation_reason
              ) THEN
            RAISE EXCEPTION
              'Aggregation Cache identity is immutable or state transition is invalid';
          END IF;
          RETURN NEW;
        END $$
        """
    )
