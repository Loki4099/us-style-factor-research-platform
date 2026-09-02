# ruff: noqa: E501
"""Authorize exact Research-owned runtime rows for physical purge.

Revision ID: 20260830_192_runtime_purge
Revises: 20260830_191_runtime_reconciler
"""

from alembic import op

revision = "20260830_192_runtime_purge"
down_revision = "20260830_191_runtime_reconciler"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION lineage.research_purge_row_allowed(
          target_schema text,target_table text,target_row jsonb
        ) RETURNS boolean LANGUAGE plpgsql AS $$
        DECLARE permitted boolean := false;
        BEGIN
          IF current_setting('style_rotation.research_purge', true) IS DISTINCT FROM
               'v0.23-research-purge' OR
             to_regclass('pg_temp.research_purge_row_allowlist') IS NULL THEN
            RETURN false;
          END IF;
          IF (target_schema,target_table) NOT IN (
            ('aggregation','aggregation_run'),
            ('aggregation','aggregation_run_cache_entry'),
            ('aggregation','aggregation_run_input'),
            ('aggregation','aggregation_run_output'),
            ('aggregation','graph_run_aggregation_binding'),
            ('aggregation','v022_trainable_aggregation_diagnostic'),
            ('aggregation','v023_trainable_fold_checkpoint'),
            ('processing','v023_node_execution_attempt'),
            ('processing','node_output_bundle'),
            ('processing','node_output_bundle_member'),
            ('experiment','v022_portfolio_cell_runtime_result'),
            ('experiment','v022_portfolio_cell_work_spec'),
            ('strategy','v022_sleeve_merge_work_spec'),
            ('strategy','v022_strategy_target_work_spec'),
            ('strategy','v022_merged_portfolio_target_path'),
            ('strategy','v022_strategy_target_path'),
            ('defense','v022_defense_decision_work_spec'),
            ('defense','v022_defense_decision_path'),
            ('workspace','v022_graph_work_consumer'),
            ('experiment','v023_suite_runtime_planning_failure'),
            ('experiment','v022_suite_runtime_plan'),
            ('experiment','v022_research_cell_evaluation_data_context_binding'),
            ('experiment','v022_research_cell'),
            ('experiment','v022_research_suite_branch'),
            ('experiment','v022_research_suite_evaluation_cohort_binding'),
            ('experiment','v022_research_suite_graph_run_binding'),
            ('experiment','v022_suite_launch_batch_child'),
            ('experiment','v022_suite_launch_batch_event'),
            ('experiment','v022_suite_launch_batch_round'),
            ('experiment','v022_suite_launch_batch'),
            ('experiment','v022_research_suite'),
            ('experiment','v022_ranking_cohort_member'),
            ('experiment','v022_ranking_cohort_release_round'),
            ('experiment','v022_ranking_cohort_release'),
            ('ops','v022_research_round_gc_object'),
            ('ops','v022_research_round_gc_tombstone'),
            ('ops','v022_research_round_gc_plan'),
            ('workspace','v022_graph_draft_revision_round'),
            ('workspace','v022_research_round'),
            ('workspace','v022_graph_change_preview'),
            ('workspace','v022_graph_draft_compile_binding'),
            ('workspace','v022_graph_draft_event'),
            ('workspace','v022_graph_draft_revision'),
            ('workspace','v022_graph_draft')
          ) THEN
            RETURN false;
          END IF;
          EXECUTE
            'SELECT EXISTS (SELECT 1 FROM pg_temp.research_purge_row_allowlist '
            'WHERE schema_name=$1 AND table_name=$2 '
            'AND row_fingerprint=md5($3::text) AND row_document=$3)'
            INTO permitted USING target_schema,target_table,target_row;
          RETURN permitted;
        END;
        $$;
        """
    )


def downgrade() -> None:
    raise RuntimeError("Research runtime purge authorization is intentionally irreversible")
