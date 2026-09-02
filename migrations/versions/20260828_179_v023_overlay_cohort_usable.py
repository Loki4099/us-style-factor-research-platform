"""Prefer only usable bars while resolving Cohort overlays.

Revision ID: 20260828_179_cohort_usable
Revises: 20260828_178_overlay_cohort_bars
"""

from alembic import op

revision = "20260828_179_cohort_usable"
down_revision = "20260828_178_overlay_cohort_bars"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
            'experiment.validate_v022_evaluation_cohort_admission_complete()'::regprocedure
          ) INTO definition;
          definition := replace(
            definition,
            $old$AND direct.session_date=session.session_date
          UNION ALL$old$,
            $new$AND direct.session_date=session.session_date
             AND direct.volume_raw>0
             AND LEAST(
                   direct.open_raw,direct.high_raw,direct.low_raw,direct.close_raw,
                   direct.adj_close,direct.open_adj,direct.high_adj,direct.low_adj,
                   direct.close_adj,direct.adjustment_factor
                 )>0
          UNION ALL$new$
          );
          definition := replace(
            definition,
            $old$WHERE binding.overlay_dataset_publication_id=NEW.dataset_publication_id
        ) observed$old$,
            $new$WHERE binding.overlay_dataset_publication_id=NEW.dataset_publication_id
             AND base.volume_raw>0
             AND LEAST(
                   base.open_raw,base.high_raw,base.low_raw,base.close_raw,
                   base.adj_close,base.open_adj,base.high_adj,base.low_adj,
                   base.close_adj,base.adjustment_factor
                 )>0
        ) observed$new$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
            'experiment.validate_v022_evaluation_cohort_admission_complete()'::regprocedure
          ) INTO definition;
          definition := replace(
            definition,
            $old$AND direct.session_date=session.session_date
             AND direct.volume_raw>0
             AND LEAST(
                   direct.open_raw,direct.high_raw,direct.low_raw,direct.close_raw,
                   direct.adj_close,direct.open_adj,direct.high_adj,direct.low_adj,
                   direct.close_adj,direct.adjustment_factor
                 )>0
          UNION ALL$old$,
            $new$AND direct.session_date=session.session_date
          UNION ALL$new$
          );
          definition := replace(
            definition,
            $old$WHERE binding.overlay_dataset_publication_id=NEW.dataset_publication_id
             AND base.volume_raw>0
             AND LEAST(
                   base.open_raw,base.high_raw,base.low_raw,base.close_raw,
                   base.adj_close,base.open_adj,base.high_adj,base.low_adj,
                   base.close_adj,base.adjustment_factor
                 )>0
        ) observed$old$,
            $new$WHERE binding.overlay_dataset_publication_id=NEW.dataset_publication_id
        ) observed$new$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )
