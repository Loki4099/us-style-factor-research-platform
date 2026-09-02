# ruff: noqa: E501
"""Resolve inherited bars in the Cohort ready-boundary guard.

Revision ID: 20260828_181_ready_overlay
Revises: 20260828_180_cohort_diag
"""

from alembic import op

revision = "20260828_181_ready_overlay"
down_revision = "20260828_180_cohort_diag"
branch_labels = None
depends_on = None

_OLD = """LEFT JOIN data.daily_bar bar
        ON bar.dataset_publication_id=NEW.dataset_publication_id
       AND bar.asset_id=security.legacy_asset_id
       AND bar.session_date=session.session_date"""

_NEW = """LEFT JOIN LATERAL (
        SELECT observed.*
          FROM (
            SELECT direct.*,0 AS source_priority
              FROM data.daily_bar direct
             WHERE direct.dataset_publication_id=NEW.dataset_publication_id
               AND direct.asset_id=security.legacy_asset_id
               AND direct.session_date=session.session_date
               AND direct.volume_raw>0
               AND LEAST(
                     direct.open_raw,direct.high_raw,direct.low_raw,direct.close_raw,
                     direct.adj_close,direct.open_adj,direct.high_adj,direct.low_adj,
                     direct.close_adj,direct.adjustment_factor
                   )>0
            UNION ALL
            SELECT base.*,1 AS source_priority
              FROM data.v023_dataset_overlay_binding binding
              JOIN data.daily_bar base
                ON base.dataset_publication_id=binding.base_dataset_publication_id
               AND base.asset_id=security.legacy_asset_id
               AND base.session_date=session.session_date
             WHERE binding.overlay_dataset_publication_id=NEW.dataset_publication_id
               AND base.volume_raw>0
               AND LEAST(
                     base.open_raw,base.high_raw,base.low_raw,base.close_raw,
                     base.adj_close,base.open_adj,base.high_adj,base.low_adj,
                     base.close_adj,base.adjustment_factor
                   )>0
          ) observed
         ORDER BY observed.source_priority
         LIMIT 1
      ) bar ON true"""


def _replace(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
            'experiment.validate_v022_evaluation_cohort_admission_complete()'::regprocedure
          ) INTO definition;
          IF position('FROM data.v023_dataset_overlay_binding binding' IN definition)>0
             AND position('LEFT JOIN LATERAL' IN definition)>0 THEN
            RETURN;
          END IF;
          IF position($target${target}$target$ IN definition)>0 THEN
            RETURN;
          END IF;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected ready-boundary daily bar join is absent';
          END IF;
          definition := replace(
            definition,$source${source}$source$,$target${target}$target$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    _replace(_OLD, _NEW)


def downgrade() -> None:
    _replace(_NEW, _OLD)
