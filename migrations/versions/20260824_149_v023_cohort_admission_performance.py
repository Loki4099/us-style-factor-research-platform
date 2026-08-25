"""Avoid repeated spilled scans in Evaluation Cohort admission validation.

Revision ID: 20260824_149_v023_cohort_perf
Revises: 20260824_148_v023_fold_ckpt
"""

from __future__ import annotations

from alembic import op

revision = "20260824_149_v023_cohort_perf"
down_revision = "20260824_148_v023_fold_ckpt"
branch_labels = None
depends_on = None


_OPTIMIZED_FUNCTION = r"""
CREATE OR REPLACE FUNCTION
  experiment.validate_v022_evaluation_cohort_admission_complete()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE invalid_live_count bigint; invalid_ready_count bigint;
BEGIN
  WITH cohort_security AS (
    SELECT DISTINCT interval.security_id
      FROM experiment.v022_cohort_eligibility_interval interval
     WHERE interval.evaluation_cohort_version_id=
           NEW.evaluation_cohort_version_id
  ), cohort_session AS (
    SELECT session.ordinal,session.session_date
      FROM experiment.v022_evaluation_cohort_session session
     WHERE session.evaluation_cohort_version_id=
           NEW.evaluation_cohort_version_id
  ), session_bar AS (
    SELECT cohort_security.security_id,session.ordinal,session.session_date,
           (
             bar.dataset_publication_id IS NOT NULL AND
             bar.volume_raw>0 AND
             LEAST(
               bar.open_raw,bar.high_raw,bar.low_raw,bar.close_raw,
               bar.adj_close,bar.open_adj,bar.high_adj,bar.low_adj,
               bar.close_adj,bar.adjustment_factor
             )>0
           ) AS is_usable
      FROM cohort_security
      JOIN catalog.security security
        ON security.security_id=cohort_security.security_id
      CROSS JOIN cohort_session session
      LEFT JOIN data.daily_bar bar
        ON bar.dataset_publication_id=NEW.dataset_publication_id
       AND bar.asset_id=security.legacy_asset_id
       AND bar.session_date=session.session_date
  ), rolling_readiness AS (
    SELECT session_bar.*,
           count(*) OVER (
             PARTITION BY security_id ORDER BY ordinal
             ROWS BETWEEN 503 PRECEDING AND CURRENT ROW
           ) AS rolling_session_count,
           count(*) FILTER (WHERE is_usable) OVER (
             PARTITION BY security_id ORDER BY ordinal
             ROWS BETWEEN 503 PRECEDING AND CURRENT ROW
           ) AS rolling_usable_count
      FROM session_bar
  ), interval_session AS (
    SELECT interval.security_id,session.session_date,
           interval.is_tradable,interval.valuation_state,
           interval.is_warmup_ready
      FROM experiment.v022_cohort_eligibility_interval interval
      JOIN cohort_session session
        ON session.session_date BETWEEN
             interval.effective_start AND interval.effective_end
     WHERE interval.evaluation_cohort_version_id=
           NEW.evaluation_cohort_version_id
  )
  SELECT count(*) FILTER (
           WHERE (interval_session.is_tradable OR
                  interval_session.valuation_state='live')
             AND NOT rolling_readiness.is_usable
         ),
         count(*) FILTER (
           WHERE interval_session.is_warmup_ready AND NOT (
             rolling_readiness.rolling_session_count=
               NEW.required_history_sessions AND
             rolling_readiness.rolling_usable_count=
               NEW.required_history_sessions
           )
         )
    INTO invalid_live_count,invalid_ready_count
    FROM interval_session
    JOIN rolling_readiness
      ON rolling_readiness.security_id=interval_session.security_id
     AND rolling_readiness.session_date=interval_session.session_date;
  IF invalid_live_count<>0 OR invalid_ready_count<>0 THEN
    RAISE EXCEPTION
      'Evaluation Cohort admission requires consecutive usable positive-volume bars';
  END IF;
  RETURN NEW;
END $$;
"""


def upgrade() -> None:
    op.execute(_OPTIMIZED_FUNCTION)


def downgrade() -> None:
    # Restoring the spill-prone implementation would reintroduce an operational
    # defect.  This operational correction is therefore deliberately irreversible.
    op.execute(
        r"""
        DO $$ BEGIN RAISE EXCEPTION
          'Cannot restore spill-prone cohort admission validation'; END $$;
        """
    )
