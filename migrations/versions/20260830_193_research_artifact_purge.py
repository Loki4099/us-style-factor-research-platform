# ruff: noqa: E501
"""Authorize exact, unshared Research root Artifact reclamation.

Revision ID: 20260830_193_artifact_purge
Revises: 20260830_192_runtime_purge
"""

from alembic import op

revision = "20260830_193_artifact_purge"
down_revision = "20260830_192_runtime_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION lineage.enforce_artifact_dependency() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE owner_id uuid; owner_status text; dependency_status text;
        BEGIN
          IF TG_OP='DELETE' AND lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN RETURN OLD; END IF;
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.product_purge', true)=
               'v0.23-product-purge' THEN RETURN OLD; END IF;
          owner_id := CASE WHEN TG_OP='DELETE' THEN OLD.artifact_id ELSE NEW.artifact_id END;
          SELECT status INTO owner_status FROM lineage.artifact WHERE artifact_id=owner_id;
          IF owner_status<>'draft' THEN
            RAISE EXCEPTION 'dependencies can only change while the owner is draft';
          END IF;
          IF TG_OP='DELETE' THEN RETURN OLD; END IF;
          SELECT status INTO dependency_status FROM lineage.artifact
           WHERE artifact_id=NEW.depends_on_artifact_id;
          IF dependency_status<>'published' THEN
            RAISE EXCEPTION 'a dependency must be published before it can be referenced';
          END IF;
          IF EXISTS (
            WITH RECURSIVE reachable(artifact_id) AS (
              SELECT NEW.depends_on_artifact_id UNION
              SELECT dependency.depends_on_artifact_id
                FROM lineage.artifact_dependency dependency
                JOIN reachable ON dependency.artifact_id=reachable.artifact_id
               WHERE TG_OP<>'UPDATE' OR
                     dependency.artifact_dependency_id<>OLD.artifact_dependency_id
            ) SELECT 1 FROM reachable WHERE artifact_id=NEW.artifact_id
          ) THEN RAISE EXCEPTION 'artifact dependency would create a cycle'; END IF;
          RETURN NEW;
        END $$;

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
            ('lineage','artifact_dependency'),
            ('lineage','artifact_invalidation'),
            ('lineage','artifact_status_event'),
            ('lineage','lineage_manifest'),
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
          ) THEN RETURN false; END IF;
          EXECUTE
            'SELECT EXISTS (SELECT 1 FROM pg_temp.research_purge_row_allowlist '
            'WHERE schema_name=$1 AND table_name=$2 '
            'AND row_fingerprint=md5($3::text) AND row_document=$3)'
            INTO permitted USING target_schema,target_table,target_row;
          RETURN permitted;
        END $$;
        """
    )


def downgrade() -> None:
    raise RuntimeError("Research Artifact purge authorization is intentionally irreversible")
