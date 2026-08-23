"""Align executable Dataset coverage with its exact Calendar boundary.

Revision ID: 20260823_145_v023_exec_coverage
Revises: 20260823_144_v023_capital_gains
"""

from __future__ import annotations

from alembic import op

revision = "20260823_145_v023_exec_coverage"
down_revision = "20260823_144_v023_capital_gains"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(_function_sql(calendar_intersection=True))


def downgrade() -> None:
    op.execute(_function_sql(calendar_intersection=False))


def _function_sql(*, calendar_intersection: bool) -> str:
    coverage_guard = (
        """
             NEW.coverage_start IS DISTINCT FROM greatest(
               dataset_coverage_start_value,
               coalesce(calendar_coverage_start_value,dataset_coverage_start_value)
             ) OR
             NEW.coverage_end IS DISTINCT FROM least(
               dataset_coverage_end_value,
               coalesce(calendar_coverage_end_value,dataset_coverage_end_value)
             ) OR
        """
        if calendar_intersection
        else """
             NEW.coverage_start IS DISTINCT FROM dataset_coverage_start_value OR
             NEW.coverage_end IS DISTINCT FROM dataset_coverage_end_value OR
        """
    )
    return f"""
        CREATE OR REPLACE FUNCTION workspace.validate_v022_compiled_execution_data_input()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE expected_binding jsonb;
                expected_security_ids jsonb;
                dataset_artifact_id_value uuid;
                dataset_artifact_type_value varchar;
                dataset_artifact_status_value varchar;
                dataset_calendar_id_value uuid;
                dataset_key_value varchar;
                dataset_version_value integer;
                dataset_coverage_start_value date;
                dataset_coverage_end_value date;
                calendar_artifact_id_value uuid;
                calendar_artifact_type_value varchar;
                calendar_artifact_status_value varchar;
                calendar_coverage_start_value date;
                calendar_coverage_end_value date;
        BEGIN
          SELECT context.resolved_data_binding_document->'bindings'->NEW.ordinal,
                 context.asset_context_document->'members'
            INTO expected_binding,expected_security_ids
            FROM workspace.v022_compiled_execution_data_context context
           WHERE context.compiled_execution_data_context_id=
                 NEW.compiled_execution_data_context_id;
          SELECT publication.artifact_id,artifact.artifact_type,artifact.status,
                 publication.calendar_version_id,publication.dataset_key,
                 publication.version_number,publication.coverage_start,
                 publication.coverage_end
            INTO dataset_artifact_id_value,dataset_artifact_type_value,
                 dataset_artifact_status_value,dataset_calendar_id_value,
                 dataset_key_value,dataset_version_value,
                 dataset_coverage_start_value,dataset_coverage_end_value
            FROM data.dataset_publication publication
            JOIN lineage.artifact artifact
              ON artifact.artifact_id=publication.artifact_id
           WHERE publication.dataset_publication_id=NEW.dataset_publication_id;
          IF NEW.calendar_version_id IS NOT NULL THEN
            SELECT version.artifact_id,artifact.artifact_type,artifact.status,
                   min(session.session_date),max(session.session_date)
              INTO calendar_artifact_id_value,calendar_artifact_type_value,
                   calendar_artifact_status_value,calendar_coverage_start_value,
                   calendar_coverage_end_value
              FROM catalog.calendar_version version
              JOIN lineage.artifact artifact
                ON artifact.artifact_id=version.artifact_id
              JOIN catalog.calendar_session session
                ON session.calendar_version_id=version.calendar_version_id
             WHERE version.calendar_version_id=NEW.calendar_version_id
             GROUP BY version.artifact_id,artifact.artifact_type,artifact.status;
          END IF;
          SELECT jsonb_agg(member->'security_id' ORDER BY member_ordinal)
            INTO expected_security_ids
            FROM jsonb_array_elements(expected_security_ids)
              WITH ORDINALITY AS item(member,member_ordinal);
          IF expected_binding IS NULL OR
             NEW.binding_document IS DISTINCT FROM expected_binding THEN
            RAISE EXCEPTION
              'Compiled Execution Data Input does not reproduce its ordered binding document';
          END IF;
          IF dataset_artifact_id_value IS DISTINCT FROM NEW.dataset_artifact_id OR
             dataset_artifact_type_value IS DISTINCT FROM 'dataset_publication' OR
             dataset_artifact_status_value IS DISTINCT FROM 'published' THEN
            RAISE EXCEPTION
              'Compiled Execution Data Input requires its exact published Dataset Publication';
          END IF;
          IF dataset_calendar_id_value IS DISTINCT FROM NEW.calendar_version_id OR
             calendar_artifact_id_value IS DISTINCT FROM NEW.calendar_artifact_id OR
             (NEW.calendar_version_id IS NOT NULL AND (
               calendar_artifact_type_value IS DISTINCT FROM 'calendar_version' OR
               calendar_artifact_status_value IS DISTINCT FROM 'published'
             )) THEN
            RAISE EXCEPTION
              'Compiled Execution Data Input requires its exact published Calendar';
          END IF;
          IF NEW.input_key IS DISTINCT FROM expected_binding->>'input_key' OR
             NEW.dataset_publication_id IS DISTINCT FROM
               (expected_binding->>'dataset_publication_id')::uuid OR
             NEW.dataset_artifact_id IS DISTINCT FROM
               (expected_binding->>'dataset_artifact_id')::uuid OR
             dataset_key_value IS DISTINCT FROM expected_binding->>'dataset_key' OR
             dataset_version_value IS DISTINCT FROM
               (expected_binding->>'dataset_version_number')::integer OR
             NEW.coverage_start IS DISTINCT FROM
               (expected_binding->>'coverage_start')::date OR
             NEW.coverage_end IS DISTINCT FROM
               (expected_binding->>'coverage_end')::date OR
             {coverage_guard}
             NEW.calendar_version_id IS DISTINCT FROM
               nullif(expected_binding->>'calendar_version_id','')::uuid OR
             NEW.calendar_artifact_id IS DISTINCT FROM
               nullif(expected_binding->>'calendar_artifact_id','')::uuid OR
             NEW.security_ids IS DISTINCT FROM expected_binding->'security_ids' OR
             NEW.security_ids IS DISTINCT FROM expected_security_ids THEN
            RAISE EXCEPTION
              'Compiled Execution Data Input columns differ from its exact binding identities';
          END IF;
          RETURN NEW;
        END $$;
    """
