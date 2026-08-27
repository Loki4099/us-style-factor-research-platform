"""Validate Cohort warmup at interval boundaries without repeated windows.

Revision ID: 20260826_165_v023_cohort_bounds
Revises: 20260826_164_v023_pricing
"""

from __future__ import annotations

from alembic import op

revision = "20260826_165_v023_cohort_bounds"
down_revision = "20260826_164_v023_pricing"
branch_labels = None
depends_on = None


_FUNCTION = r"""
CREATE OR REPLACE FUNCTION
  experiment.validate_v022_evaluation_cohort_admission_complete()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE invalid_live_count bigint; invalid_ready_count bigint;
BEGIN
  SELECT count(*)
    INTO invalid_live_count
    FROM experiment.v022_cohort_eligibility_interval interval
    JOIN experiment.v022_evaluation_cohort_session session
      ON session.evaluation_cohort_version_id=
         interval.evaluation_cohort_version_id
     AND session.session_date BETWEEN
         interval.effective_start AND interval.effective_end
    JOIN catalog.security security
      ON security.security_id=interval.security_id
    LEFT JOIN data.daily_bar bar
      ON bar.dataset_publication_id=NEW.dataset_publication_id
     AND bar.asset_id=security.legacy_asset_id
     AND bar.session_date=session.session_date
   WHERE interval.evaluation_cohort_version_id=
         NEW.evaluation_cohort_version_id
     AND (interval.is_tradable OR interval.valuation_state='live')
     AND NOT (
       bar.dataset_publication_id IS NOT NULL AND
       bar.volume_raw>0 AND
       LEAST(
         bar.open_raw,bar.high_raw,bar.low_raw,bar.close_raw,
         bar.adj_close,bar.open_adj,bar.high_adj,bar.low_adj,
         bar.close_adj,bar.adjustment_factor
       )>0
     );

  WITH ready_boundary AS (
    SELECT interval.security_id,boundary.ordinal
      FROM experiment.v022_cohort_eligibility_interval interval
      JOIN LATERAL (
        SELECT session.ordinal
          FROM experiment.v022_evaluation_cohort_session session
         WHERE session.evaluation_cohort_version_id=
               interval.evaluation_cohort_version_id
           AND session.session_date BETWEEN
               interval.effective_start AND interval.effective_end
         ORDER BY session.ordinal
         LIMIT 1
      ) boundary ON true
     WHERE interval.evaluation_cohort_version_id=
           NEW.evaluation_cohort_version_id
       AND interval.is_warmup_ready
  ), boundary_history AS (
    SELECT boundary.security_id,boundary.ordinal,
           count(session.session_date) AS session_count,
           count(*) FILTER (
             WHERE bar.dataset_publication_id IS NOT NULL
               AND bar.volume_raw>0
               AND LEAST(
                 bar.open_raw,bar.high_raw,bar.low_raw,bar.close_raw,
                 bar.adj_close,bar.open_adj,bar.high_adj,bar.low_adj,
                 bar.close_adj,bar.adjustment_factor
               )>0
           ) AS usable_count
      FROM ready_boundary boundary
      JOIN catalog.security security
        ON security.security_id=boundary.security_id
      LEFT JOIN experiment.v022_evaluation_cohort_session session
        ON session.evaluation_cohort_version_id=
           NEW.evaluation_cohort_version_id
       AND session.ordinal BETWEEN
           boundary.ordinal-(NEW.required_history_sessions-1)
           AND boundary.ordinal
      LEFT JOIN data.daily_bar bar
        ON bar.dataset_publication_id=NEW.dataset_publication_id
       AND bar.asset_id=security.legacy_asset_id
       AND bar.session_date=session.session_date
     GROUP BY boundary.security_id,boundary.ordinal
  )
  SELECT count(*)
    INTO invalid_ready_count
    FROM boundary_history
   WHERE session_count<>NEW.required_history_sessions
      OR usable_count<>NEW.required_history_sessions;

  IF invalid_live_count<>0 OR invalid_ready_count<>0 THEN
    RAISE EXCEPTION
      'Evaluation Cohort admission requires consecutive usable positive-volume bars';
  END IF;
  RETURN NEW;
END $$;
"""


def upgrade() -> None:
    op.execute(_FUNCTION)


def downgrade() -> None:
    # Restoring the repeated rolling-window implementation is an operational
    # regression and provides no compatibility benefit.
    op.execute(
        r"""
        DO $$ BEGIN RAISE EXCEPTION
          'Cannot restore repeated cohort admission window validation'; END $$;
        """
    )
