# ruff: noqa: E501
"""Authorize exact, transaction-local Research purge rows.

Revision ID: 20260830_186_research_purge
Revises: 20260830_185_current_input
"""

from alembic import op

revision = "20260830_186_research_purge"
down_revision = "20260830_185_current_input"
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
            ('experiment','v022_portfolio_cell_work_spec'),
            ('strategy','v022_sleeve_merge_work_spec'),
            ('defense','v022_defense_decision_work_spec'),
            ('strategy','v022_strategy_target_work_spec'),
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

        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.product_purge', true) =
               'v0.23-product-purge' AND
             TG_TABLE_SCHEMA IN ('product','lineage') THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;

        CREATE OR REPLACE FUNCTION experiment.reject_v022_suite_launch_batch_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION 'v0.22 Suite Launch Batch identity is append-only';
        END;
        $$;

        CREATE OR REPLACE FUNCTION ops.guard_v022_research_round_gc_plan_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' OR
             OLD.research_round_gc_plan_id IS DISTINCT FROM NEW.research_round_gc_plan_id OR
             OLD.artifact_id IS DISTINCT FROM NEW.artifact_id OR
             OLD.research_round_id IS DISTINCT FROM NEW.research_round_id OR
             OLD.plan_fingerprint IS DISTINCT FROM NEW.plan_fingerprint OR
             OLD.object_count IS DISTINCT FROM NEW.object_count OR
             OLD.manifest_count IS DISTINCT FROM NEW.manifest_count OR
             OLD.estimated_bytes IS DISTINCT FROM NEW.estimated_bytes OR
             OLD.created_at IS DISTINCT FROM NEW.created_at OR
             OLD.status='completed' OR
             (OLD.status='planned' AND NEW.status NOT IN ('planned','running','failed')) OR
             (OLD.status='running' AND NEW.status NOT IN ('running','completed','failed')) OR
             (OLD.status='failed' AND NEW.status NOT IN ('failed','running')) THEN
            RAISE EXCEPTION 'Research Round GC Plan is immutable or transition is illegal';
          END IF;
          RETURN NEW;
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.product_purge', true) =
               'v0.23-product-purge' AND
             TG_TABLE_SCHEMA IN ('product','lineage') THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;
        CREATE OR REPLACE FUNCTION experiment.reject_v022_suite_launch_batch_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'v0.22 Suite Launch Batch identity is append-only';
        END;
        $$;
        CREATE OR REPLACE FUNCTION ops.guard_v022_research_round_gc_plan_update()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.research_round_gc_plan_id IS DISTINCT FROM NEW.research_round_gc_plan_id OR
             OLD.artifact_id IS DISTINCT FROM NEW.artifact_id OR
             OLD.research_round_id IS DISTINCT FROM NEW.research_round_id OR
             OLD.plan_fingerprint IS DISTINCT FROM NEW.plan_fingerprint OR
             OLD.object_count IS DISTINCT FROM NEW.object_count OR
             OLD.manifest_count IS DISTINCT FROM NEW.manifest_count OR
             OLD.estimated_bytes IS DISTINCT FROM NEW.estimated_bytes OR
             OLD.created_at IS DISTINCT FROM NEW.created_at OR
             OLD.status='completed' OR
             (OLD.status='planned' AND NEW.status NOT IN ('planned','running','failed')) OR
             (OLD.status='running' AND NEW.status NOT IN ('running','completed','failed')) OR
             (OLD.status='failed' AND NEW.status NOT IN ('failed','running')) THEN
            RAISE EXCEPTION 'Research Round GC Plan is immutable or transition is illegal';
          END IF;
          RETURN NEW;
        END;
        $$;
        DROP FUNCTION lineage.research_purge_row_allowed(text,text,jsonb);
        """
    )
