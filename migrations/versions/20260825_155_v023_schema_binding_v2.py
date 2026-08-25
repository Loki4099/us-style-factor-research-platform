"""Validate v0.23 Feature Schema bindings against Factor definitions.

Revision ID: 20260825_155_v023_schema_bind_v2
Revises: 20260825_154_v023_schema_v2
"""

from alembic import op

revision = "20260825_155_v023_schema_bind_v2"
down_revision = "20260825_154_v023_schema_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION workspace.validate_v022_compiled_feature_schema_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE mode varchar;
        DECLARE expected_keys jsonb;
        DECLARE schema_keys jsonb;
        DECLARE schema_version integer;
        DECLARE schema_artifact_status varchar;
        BEGIN
          SELECT version.execution_mode
            INTO mode
            FROM workspace.compiled_aggregation_instance instance
            JOIN aggregation.aggregation_version version
              ON version.aggregation_version_id=instance.aggregation_version_id
           WHERE instance.compiled_aggregation_instance_id=
                 NEW.compiled_aggregation_instance_id;

          SELECT schema.version_number,
                 schema.ordered_feature_document->'ordered_feature_keys',
                 artifact.status
            INTO schema_version,schema_keys,schema_artifact_status
            FROM aggregation.v022_feature_schema_version schema
            JOIN lineage.artifact artifact ON artifact.artifact_id=schema.artifact_id
           WHERE schema.feature_schema_version_id=NEW.feature_schema_version_id;

          IF schema_version=2 THEN
            SELECT binding.aggregation_document->'ordered_definition_ids'
              INTO expected_keys
              FROM workspace.v023_compiled_aggregation_v2_binding binding
             WHERE binding.compiled_aggregation_instance_id=
                   NEW.compiled_aggregation_instance_id
             ORDER BY binding.member_ordinal
             LIMIT 1;
          ELSE
            SELECT jsonb_agg(variant.variant_key ORDER BY input.ordinal)
              INTO expected_keys
              FROM workspace.compiled_aggregation_input input
              JOIN workspace.compiled_feature_occurrence occurrence
                ON occurrence.compiled_feature_occurrence_id=
                   input.compiled_feature_occurrence_id
              JOIN processing.feature_version feature_version
                ON feature_version.feature_version_id=occurrence.feature_version_id
              JOIN processing.feature_variant variant
                ON variant.feature_variant_id=feature_version.feature_variant_id
             WHERE input.compiled_aggregation_instance_id=
                   NEW.compiled_aggregation_instance_id;
          END IF;

          IF mode IS DISTINCT FROM 'supervised' OR
             schema_version NOT IN (1,2) OR
             expected_keys IS NULL OR
             schema_keys IS DISTINCT FROM expected_keys OR
             schema_artifact_status IS DISTINCT FROM 'published' THEN
            RAISE EXCEPTION
              'Compiled Feature Schema binding is not exact and published';
          END IF;
          RETURN NEW;
        END $$;
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "v0.23 Feature Schema v2 binding validation is append-only and cannot be downgraded"
    )
