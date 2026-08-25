# ruff: noqa: E501
"""Include v0.23 materializations in exact Suite Plan lineage.

Revision ID: 20260825_156_v023_plan_lineage
Revises: 20260825_155_v023_schema_bind_v2
"""

from alembic import op

revision = "20260825_156_v023_plan_lineage"
down_revision = "20260825_155_v023_schema_bind_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION experiment.validate_v022_suite_runtime_plan_complete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE plan_status varchar; strategy_count integer; defense_count integer;
                merge_count integer; cell_count integer; consumer_count integer;
                plan_artifact_fingerprint varchar; evaluation_context_count integer;
                matched_evaluation_context_count integer;
                materialization_dependency_count integer;
        BEGIN
          SELECT status,semantic_fingerprint
            INTO plan_status,plan_artifact_fingerprint FROM lineage.artifact
           WHERE artifact_id=NEW.artifact_id;
          SELECT count(*) INTO strategy_count
            FROM strategy.v022_strategy_target_work_spec
           WHERE suite_runtime_plan_id=NEW.suite_runtime_plan_id;
          SELECT count(*) INTO defense_count
            FROM defense.v022_defense_decision_work_spec
           WHERE suite_runtime_plan_id=NEW.suite_runtime_plan_id;
          SELECT count(*) INTO merge_count
            FROM strategy.v022_sleeve_merge_work_spec
           WHERE suite_runtime_plan_id=NEW.suite_runtime_plan_id;
          SELECT count(*) INTO cell_count
            FROM experiment.v022_portfolio_cell_work_spec
           WHERE suite_runtime_plan_id=NEW.suite_runtime_plan_id;
          SELECT count(*) INTO consumer_count
            FROM workspace.v022_graph_work_consumer consumer
           WHERE consumer.graph_run_id=NEW.graph_run_id
             AND consumer.occurrence_kind IN (
               'strategy_target','defense_decision','sleeve_merge','portfolio_cell'
              ) AND consumer.released_at IS NULL;
          SELECT count(*) INTO evaluation_context_count FROM (
            SELECT DISTINCT work.portfolio_evaluation_data_context_id
              FROM experiment.v022_portfolio_cell_work_spec work
             WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
          ) expected_context;
          materialization_dependency_count :=
            (NEW.v023_signal_materialization_artifact_id IS NOT NULL)::integer +
            (NEW.v023_factor_materialization_artifact_id IS NOT NULL)::integer;
          IF plan_status IS DISTINCT FROM 'published' OR
             plan_artifact_fingerprint IS DISTINCT FROM
               NEW.artifact_semantic_fingerprint OR
             strategy_count<>NEW.strategy_target_work_count OR
             defense_count<>NEW.defense_decision_work_count OR
             merge_count<>NEW.sleeve_merge_work_count OR
             cell_count<>NEW.portfolio_cell_work_count OR
             consumer_count<>NEW.total_work_count THEN
            RAISE EXCEPTION 'Suite Runtime Plan is not a complete published typed DAG';
          END IF;
          IF (SELECT count(*) FROM lineage.artifact_dependency dependency
               WHERE dependency.artifact_id=NEW.artifact_id)<>
                 3+evaluation_context_count+materialization_dependency_count OR
             NOT EXISTS (
               SELECT 1
                 FROM lineage.artifact_dependency dependency
                 JOIN experiment.v022_research_suite suite
                   ON suite.artifact_id=dependency.depends_on_artifact_id
                WHERE dependency.artifact_id=NEW.artifact_id
                  AND dependency.role='research_suite'
                  AND dependency.ordinal=0
                  AND suite.research_suite_id=NEW.research_suite_id
             ) OR NOT EXISTS (
               SELECT 1
                 FROM lineage.artifact_dependency dependency
                 JOIN workspace.v022_compiled_execution_data_context context
                   ON context.artifact_id=dependency.depends_on_artifact_id
                WHERE dependency.artifact_id=NEW.artifact_id
                  AND dependency.role='execution_data_context'
                  AND dependency.ordinal=1
                  AND context.compiled_execution_data_context_id=
                      NEW.compiled_execution_data_context_id
             ) OR NOT EXISTS (
               SELECT 1
                 FROM lineage.artifact_dependency dependency
                 JOIN workspace.v022_catalog_release release
                   ON release.artifact_id=dependency.depends_on_artifact_id
                WHERE dependency.artifact_id=NEW.artifact_id
                  AND dependency.role='catalog_release'
                  AND dependency.ordinal=2
                  AND release.catalog_release_id=NEW.catalog_release_id
             ) OR (
               NEW.v023_signal_materialization_artifact_id IS NOT NULL AND
               NOT EXISTS (
                 SELECT 1 FROM lineage.artifact_dependency dependency
                  WHERE dependency.artifact_id=NEW.artifact_id
                    AND dependency.depends_on_artifact_id=
                        NEW.v023_signal_materialization_artifact_id
                    AND dependency.role='v023_signal_materialization'
                    AND dependency.ordinal=0
               )
             ) OR (
               NEW.v023_factor_materialization_artifact_id IS NOT NULL AND
               NOT EXISTS (
                 SELECT 1 FROM lineage.artifact_dependency dependency
                  WHERE dependency.artifact_id=NEW.artifact_id
                    AND dependency.depends_on_artifact_id=
                        NEW.v023_factor_materialization_artifact_id
                    AND dependency.role='v023_factor_materialization'
                    AND dependency.ordinal=0
               )
             ) THEN
            RAISE EXCEPTION 'Suite Runtime Plan has incomplete or extra exact lineage';
          END IF;
          SELECT count(*) INTO matched_evaluation_context_count
            FROM (
              SELECT context.artifact_id,
                     row_number() OVER (
                       ORDER BY context.evaluation_context_ordinal,
                                context.evaluation_matrix_policy_id,
                                context.portfolio_evaluation_data_context_id
                     )-1 AS dependency_ordinal
                FROM experiment.v022_portfolio_cell_work_spec work
                JOIN experiment.v022_portfolio_evaluation_data_context context
                  ON context.portfolio_evaluation_data_context_id=
                     work.portfolio_evaluation_data_context_id
               WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
               GROUP BY context.artifact_id,context.evaluation_context_ordinal,
                        context.evaluation_matrix_policy_id,
                        context.portfolio_evaluation_data_context_id
            ) expected
            JOIN lineage.artifact_dependency dependency
              ON dependency.artifact_id=NEW.artifact_id
             AND dependency.depends_on_artifact_id=expected.artifact_id
             AND dependency.role='portfolio_evaluation_data_context'
             AND dependency.ordinal=expected.dependency_ordinal;
          IF matched_evaluation_context_count<>evaluation_context_count THEN
            RAISE EXCEPTION 'Suite Runtime Plan is missing its exact ordered Evaluation Data Context lineage';
          END IF;
          IF EXISTS (
            SELECT 1 FROM strategy.v022_strategy_target_work_spec work
             WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_dependency dependency
                  WHERE dependency.upstream_work_item_id=
                        work.source_aggregation_work_item_id
                    AND dependency.downstream_work_item_id=work.graph_work_item_id
                    AND dependency.dependency_kind='required'
               )
          ) OR EXISTS (
            SELECT 1 FROM defense.v022_defense_decision_work_spec work
             WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_dependency dependency
                  WHERE dependency.upstream_work_item_id=
                        work.source_strategy_work_item_id
                    AND dependency.downstream_work_item_id=work.graph_work_item_id
                    AND dependency.dependency_kind='required'
               )
          ) OR EXISTS (
            SELECT 1 FROM strategy.v022_sleeve_merge_work_spec work
             WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
               AND (
                 NOT EXISTS (
                   SELECT 1 FROM workspace.v022_graph_work_dependency dependency
                    WHERE dependency.upstream_work_item_id=
                          work.source_strategy_work_item_id
                      AND dependency.downstream_work_item_id=work.graph_work_item_id
                      AND dependency.dependency_kind='required'
                 ) OR (
                   work.source_defense_work_item_id IS NOT NULL AND NOT EXISTS (
                     SELECT 1 FROM workspace.v022_graph_work_dependency dependency
                      WHERE dependency.upstream_work_item_id=
                            work.source_defense_work_item_id
                        AND dependency.downstream_work_item_id=work.graph_work_item_id
                        AND dependency.dependency_kind='required'
                   )
                 )
               )
          ) OR EXISTS (
            SELECT 1 FROM experiment.v022_portfolio_cell_work_spec work
             WHERE work.suite_runtime_plan_id=NEW.suite_runtime_plan_id
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_dependency dependency
                  WHERE dependency.upstream_work_item_id=work.source_merge_work_item_id
                    AND dependency.downstream_work_item_id=work.graph_work_item_id
                    AND dependency.dependency_kind='required'
               )
          ) THEN
            RAISE EXCEPTION 'Suite Runtime Plan has incomplete typed dependency edges';
          END IF;
          RETURN NEW;
        END $$;
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "v0.23 Suite Plan materialization lineage is append-only and cannot be downgraded"
    )
