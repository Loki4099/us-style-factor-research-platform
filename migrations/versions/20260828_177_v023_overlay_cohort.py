# ruff: noqa: E501
"""Allow immutable current overlays to reuse an equivalent benchmark calendar.

Revision ID: 20260828_177_overlay_cohort
Revises: 20260828_176_input_overlay_count
"""

from alembic import op

revision = "20260828_177_overlay_cohort"
down_revision = "20260828_176_input_overlay_count"
branch_labels = None
depends_on = None

_OLD_UNRESOLVED = """AND batch.evidence_status<>'confirmed') AS unresolved_count"""
_NEW_UNRESOLVED = """AND batch.effective_session<=NEW.evaluation_end
                 AND batch.evidence_status<>'confirmed') AS unresolved_count"""

_OLD_BENCHMARK = """) AS has_spy
        INTO benchmark_row"""
_NEW_BENCHMARK = """) AS has_spy,
             NOT EXISTS (
               (SELECT session_date FROM catalog.calendar_session
                 WHERE calendar_version_id=NEW.calendar_version_id
                   AND session_date BETWEEN NEW.warmup_start AND NEW.evaluation_end)
               EXCEPT
               (SELECT session_date FROM catalog.calendar_session
                 WHERE calendar_version_id=publication.calendar_version_id
                   AND session_date BETWEEN NEW.warmup_start AND NEW.evaluation_end)
             ) AND NOT EXISTS (
               (SELECT session_date FROM catalog.calendar_session
                 WHERE calendar_version_id=publication.calendar_version_id
                   AND session_date BETWEEN NEW.warmup_start AND NEW.evaluation_end)
               EXCEPT
               (SELECT session_date FROM catalog.calendar_session
                 WHERE calendar_version_id=NEW.calendar_version_id
                   AND session_date BETWEEN NEW.warmup_start AND NEW.evaluation_end)
             ) AS calendar_compatible
        INTO benchmark_row"""

_OLD_CHECK = (
    "benchmark_row.calendar_version_id IS DISTINCT FROM NEW.calendar_version_id OR"
)
_NEW_CHECK = "benchmark_row.calendar_compatible IS DISTINCT FROM true OR"


def _replace(pairs: tuple[tuple[str, str], ...]) -> None:
    values = ",".join(
        f"($old{i}${old}$old{i}$,$new{i}${new}$new{i}$)"
        for i, (old, new) in enumerate(pairs)
    )
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text; pair record;
        BEGIN
          SELECT pg_get_functiondef(
            'experiment.validate_v022_evaluation_cohort_version()'::regprocedure
          ) INTO definition;
          FOR pair IN SELECT * FROM (VALUES {values}) AS changes(old_text,new_text)
          LOOP
            IF position(pair.old_text IN definition)=0 THEN
              RAISE EXCEPTION 'Expected Evaluation Cohort guard fragment is absent';
            END IF;
            definition := replace(definition,pair.old_text,pair.new_text);
          END LOOP;
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    _replace(
        (
            (_OLD_UNRESOLVED, _NEW_UNRESOLVED),
            (_OLD_BENCHMARK, _NEW_BENCHMARK),
            (_OLD_CHECK, _NEW_CHECK),
        )
    )


def downgrade() -> None:
    _replace(
        (
            (_NEW_UNRESOLVED, _OLD_UNRESOLVED),
            (_NEW_BENCHMARK, _OLD_BENCHMARK),
            (_NEW_CHECK, _OLD_CHECK),
        )
    )
