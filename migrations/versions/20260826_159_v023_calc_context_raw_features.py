"""Validate native v0.23 Calculation Context Raw Features by Catalog Release.

Revision ID: 20260826_159_v023_calc_raw
Revises: 20260826_158_v023_factor_reuse
"""

from alembic import op

revision = "20260826_159_v023_calc_raw"
down_revision = "20260826_158_v023_factor_reuse"
branch_labels = None
depends_on = None


_LEGACY_EXPECTED_RAW_FEATURES = """
          SELECT jsonb_agg(to_jsonb(occurrence.feature_version_id::text)
                           ORDER BY occurrence.feature_version_id::text)
            INTO expected_raw_features
            FROM workspace.v022_compiled_execution_data_context compiled_context
            JOIN workspace.compiled_feature_occurrence occurrence
              ON occurrence.compiled_research_graph_id=
                   compiled_context.compiled_research_graph_id
             AND occurrence.production_kind='raw_input'
           WHERE compiled_context.compiled_execution_data_context_id=
                   NEW.compiled_execution_data_context_id;
"""


def upgrade() -> None:
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION
          processing.validate_v022_compiled_context_calculation_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE calculation_row record; input_row record;
                expected_raw_features jsonb;
                native_v023_aggregation boolean := false;
                native_raw_feature_count integer := 0;
        BEGIN
          SELECT context.*,artifact.status AS artifact_status
            INTO calculation_row
            FROM processing.v022_calculation_context context
            JOIN lineage.artifact artifact ON artifact.artifact_id=context.artifact_id
           WHERE context.calculation_context_id=NEW.calculation_context_id;
          SELECT input.dataset_publication_id,input.calendar_version_id,
                 input.coverage_start,input.coverage_end,input.security_ids
            INTO input_row
            FROM workspace.v022_compiled_execution_data_input input
           WHERE input.compiled_execution_data_context_id=
                   NEW.compiled_execution_data_context_id
             AND input.input_key='canonical_market_bars';
          {_LEGACY_EXPECTED_RAW_FEATURES}
          IF expected_raw_features IS NULL THEN
            SELECT EXISTS (
              SELECT 1
                FROM workspace.v022_compiled_execution_data_context compiled_context
                JOIN workspace.v023_compiled_aggregation_v2_binding aggregation_binding
                  ON aggregation_binding.compiled_research_graph_id=
                       compiled_context.compiled_research_graph_id
               WHERE compiled_context.compiled_execution_data_context_id=
                       NEW.compiled_execution_data_context_id
            ) INTO native_v023_aggregation;
          END IF;
          IF native_v023_aggregation THEN
            SELECT jsonb_agg(to_jsonb(feature.feature_version_id::text)
                             ORDER BY feature.feature_version_id::text),
                   count(*)
              INTO expected_raw_features,native_raw_feature_count
              FROM workspace.v022_compiled_execution_data_context compiled_context
              JOIN workspace.compiled_research_graph graph
                ON graph.compiled_research_graph_id=
                     compiled_context.compiled_research_graph_id
              JOIN workspace.v022_catalog_release_component component
                ON component.catalog_release_id=graph.catalog_release_id
               AND component.component_kind='feature_version'
              JOIN processing.feature_version feature
                ON feature.artifact_id=component.component_artifact_id
              JOIN processing.feature_variant variant
                ON variant.feature_variant_id=feature.feature_variant_id
             WHERE compiled_context.compiled_execution_data_context_id=
                     NEW.compiled_execution_data_context_id
               AND variant.variant_key IN (
                 'adjusted_close','close_raw','volume_raw'
               );
          END IF;
          IF calculation_row.calculation_context_id IS NULL OR
             calculation_row.artifact_status IS DISTINCT FROM 'published' OR
             input_row.dataset_publication_id IS DISTINCT FROM
               calculation_row.dataset_publication_id OR
             input_row.calendar_version_id IS DISTINCT FROM
               calculation_row.calendar_version_id OR
             input_row.coverage_start IS DISTINCT FROM calculation_row.coverage_start OR
             input_row.coverage_end IS DISTINCT FROM calculation_row.coverage_end OR
             input_row.security_ids IS DISTINCT FROM calculation_row.security_ids OR
             (native_v023_aggregation AND native_raw_feature_count<>3) OR
             expected_raw_features IS DISTINCT FROM
               calculation_row.raw_feature_version_ids THEN
            RAISE EXCEPTION
              'Compiled Context does not reproduce the Processing Calculation Context';
          END IF;
          RETURN NEW;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION
          processing.validate_v022_compiled_context_calculation_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE calculation_row record; input_row record;
                expected_raw_features jsonb;
        BEGIN
          SELECT context.*,artifact.status AS artifact_status
            INTO calculation_row
            FROM processing.v022_calculation_context context
            JOIN lineage.artifact artifact ON artifact.artifact_id=context.artifact_id
           WHERE context.calculation_context_id=NEW.calculation_context_id;
          SELECT input.dataset_publication_id,input.calendar_version_id,
                 input.coverage_start,input.coverage_end,input.security_ids
            INTO input_row
            FROM workspace.v022_compiled_execution_data_input input
           WHERE input.compiled_execution_data_context_id=
                   NEW.compiled_execution_data_context_id
             AND input.input_key='canonical_market_bars';
          {_LEGACY_EXPECTED_RAW_FEATURES}
          IF calculation_row.calculation_context_id IS NULL OR
             calculation_row.artifact_status IS DISTINCT FROM 'published' OR
             input_row.dataset_publication_id IS DISTINCT FROM
               calculation_row.dataset_publication_id OR
             input_row.calendar_version_id IS DISTINCT FROM
               calculation_row.calendar_version_id OR
             input_row.coverage_start IS DISTINCT FROM calculation_row.coverage_start OR
             input_row.coverage_end IS DISTINCT FROM calculation_row.coverage_end OR
             input_row.security_ids IS DISTINCT FROM calculation_row.security_ids OR
             expected_raw_features IS DISTINCT FROM
               calculation_row.raw_feature_version_ids THEN
            RAISE EXCEPTION
              'Compiled Context does not reproduce the Processing Calculation Context';
          END IF;
          RETURN NEW;
        END $$;
        """
    )
