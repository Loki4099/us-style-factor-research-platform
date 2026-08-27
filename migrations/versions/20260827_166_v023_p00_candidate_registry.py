"""Decouple P00 candidate universes from its allocation registry.

Revision ID: 20260827_166_v023_p00_candidate
Revises: 20260826_165_v023_cohort_bounds
"""

# ruff: noqa: E501

from __future__ import annotations

from alembic import op

revision = "20260827_166_v023_p00_candidate"
down_revision = "20260826_165_v023_cohort_bounds"
branch_labels = None
depends_on = None

_OLD_DECLARE = """                package_fingerprint_value varchar; binding record;"""
_NEW_DECLARE = """                package_fingerprint_value varchar;
                package_input_policy_value jsonb; binding record;"""

_OLD_SELECT = """          SELECT version.artifact_id,artifact.status,version.version_fingerprint
            INTO package_artifact_id_value,package_artifact_status_value,
                 package_fingerprint_value
            FROM defense.defense_version version"""
_NEW_SELECT = """          SELECT version.artifact_id,artifact.status,version.version_fingerprint,
                 version.input_policy
            INTO package_artifact_id_value,package_artifact_status_value,
                 package_fingerprint_value,package_input_policy_value
            FROM defense.defense_version version"""

_OLD_EXPLICIT_GUARD = """          IF risk_selection_kind_value='explicit_security_selection' THEN
            IF risk_selection_group_value NOT IN ('stock','fund') OR
               binding.asset_registry_release_id IS DISTINCT FROM
                 risk_registry_release_id_value OR
               binding.asset_registry_artifact_id IS DISTINCT FROM
                 risk_registry_artifact_id_value THEN
              RAISE EXCEPTION 'Compiled Defense Execution Context explicit risk universe is incompatible';
            END IF;"""
_NEW_EXPLICIT_GUARD = """          IF risk_selection_kind_value='explicit_security_selection' THEN
            IF risk_selection_group_value IS NULL OR
               NOT COALESCE(
                 package_input_policy_value->'supported_explicit_selection_groups'
                   ? risk_selection_group_value,
                 false
               ) THEN
              RAISE EXCEPTION 'Compiled Defense Execution Context explicit risk universe is incompatible';
            END IF;"""


def _replace(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
                   'defense.validate_v022_compiled_defense_execution_context()'
                   ::regprocedure
                 ) INTO definition;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected Defense Context validator fragment is absent';
          END IF;
          definition := replace(
            definition,
            $source${source}$source$,
            $target${target}$target$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    _replace(_OLD_DECLARE, _NEW_DECLARE)
    _replace(_OLD_SELECT, _NEW_SELECT)
    _replace(_OLD_EXPLICIT_GUARD, _NEW_EXPLICIT_GUARD)


def downgrade() -> None:
    _replace(_NEW_EXPLICIT_GUARD, _OLD_EXPLICIT_GUARD)
    _replace(_NEW_SELECT, _OLD_SELECT)
    _replace(_NEW_DECLARE, _OLD_DECLARE)
