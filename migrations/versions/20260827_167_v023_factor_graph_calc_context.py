"""Allow every native v0.23 Factor Graph to bind canonical Raw payloads.

Revision ID: 20260827_167_v023_factor_calc
Revises: 20260827_166_v023_p00_candidate
"""

from alembic import op

revision = "20260827_167_v023_factor_calc"
down_revision = "20260827_166_v023_p00_candidate"
branch_labels = None
depends_on = None


def _function_sql(*, graph_predicate: str, flag_name: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION
          processing.validate_v022_compiled_context_calculation_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE calculation_row record; input_row record;
                expected_raw_features jsonb;
                {flag_name} boolean := false;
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
          IF expected_raw_features IS NULL THEN
            SELECT EXISTS ({graph_predicate}) INTO {flag_name};
          END IF;
          IF {flag_name} THEN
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
             ({flag_name} AND native_raw_feature_count<>3) OR
             expected_raw_features IS DISTINCT FROM
               calculation_row.raw_feature_version_ids THEN
            RAISE EXCEPTION
              'Compiled Context does not reproduce the Processing Calculation Context';
          END IF;
          RETURN NEW;
        END $$;
    """


def upgrade() -> None:
    op.execute(
        _function_sql(
            flag_name="native_v023_factor_graph",
            graph_predicate="""
              SELECT 1
                FROM workspace.v022_compiled_execution_data_context compiled_context
                JOIN workspace.compiled_research_graph graph
                  ON graph.compiled_research_graph_id=
                       compiled_context.compiled_research_graph_id
               WHERE compiled_context.compiled_execution_data_context_id=
                       NEW.compiled_execution_data_context_id
                 AND jsonb_typeof(graph.normalized_graph->'v023_feature_selection')=
                       'object'
                 AND jsonb_typeof(
                       graph.normalized_graph->'v023_feature_selection'
                                             ->'ordered_definition_ids'
                     )='array'
                 AND jsonb_array_length(
                       graph.normalized_graph->'v023_feature_selection'
                                             ->'ordered_definition_ids'
                     )>0
            """,
        )
    )


def downgrade() -> None:
    op.execute(
        _function_sql(
            flag_name="native_v023_aggregation",
            graph_predicate="""
              SELECT 1
                FROM workspace.v022_compiled_execution_data_context compiled_context
                JOIN workspace.v023_compiled_aggregation_v2_binding aggregation_binding
                  ON aggregation_binding.compiled_research_graph_id=
                       compiled_context.compiled_research_graph_id
               WHERE compiled_context.compiled_execution_data_context_id=
                       NEW.compiled_execution_data_context_id
            """,
        )
    )
