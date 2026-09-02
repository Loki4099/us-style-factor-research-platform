"""Expose immutable Cohort admission mismatch counts.

Revision ID: 20260828_180_cohort_diag
Revises: 20260828_179_cohort_usable
"""

from alembic import op

revision = "20260828_180_cohort_diag"
down_revision = "20260828_179_cohort_usable"
branch_labels = None
depends_on = None

_OLD = """RAISE EXCEPTION
      'Evaluation Cohort admission requires consecutive usable positive-volume bars';"""
_NEW = (
    "RAISE EXCEPTION\n"
    "      'Evaluation Cohort admission requires consecutive usable positive-volume bars "
    "(live=%, ready=%)',\n"
    "      invalid_live_count,invalid_ready_count;"
)


def _replace(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
            'experiment.validate_v022_evaluation_cohort_admission_complete()'::regprocedure
          ) INTO definition;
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
