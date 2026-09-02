# ruff: noqa: E501
"""Install the final runtime reconciler and purge authorization.

Revision ID: 20260830_191_runtime_reconciler
Revises: 20260830_190_runtime_lifecycle
"""

from alembic import op

revision = "20260830_191_runtime_reconciler"
down_revision = "20260830_190_runtime_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION workspace.v022_release_graph_run(run_id uuid)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE closed record;
        BEGIN
          PERFORM 1 FROM workspace.v022_graph_run WHERE graph_run_id=run_id FOR UPDATE;
          IF NOT FOUND THEN RAISE EXCEPTION 'graph run not found'; END IF;
          UPDATE workspace.v022_graph_run
             SET cancel_requested_at=coalesce(cancel_requested_at,now()),
                 status='cancelled',completed_at=coalesce(completed_at,now())
           WHERE graph_run_id=run_id AND status NOT IN ('completed','failed','cancelled');
          UPDATE workspace.v022_graph_work_consumer SET released_at=coalesce(released_at,now())
           WHERE graph_run_id=run_id;
          FOR closed IN
            UPDATE workspace.v022_graph_work_item item
               SET status='cancelled',cancel_requested_at=coalesce(cancel_requested_at,now()),
                   lease_owner=NULL,lease_expires_at=NULL,
                   lease_generation=lease_generation+1,fencing_token=fencing_token+1,
                   failure_details=jsonb_build_object('reason','last_consumer_released'),
                   updated_at=now()
             WHERE item.graph_work_item_id IN (
               SELECT graph_work_item_id FROM workspace.v022_graph_work_consumer
                WHERE graph_run_id=run_id)
               AND item.status IN ('queued','running')
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_consumer active
                  WHERE active.graph_work_item_id=item.graph_work_item_id
                    AND active.released_at IS NULL)
            RETURNING item.graph_work_item_id,item.failure_details
          LOOP
            PERFORM workspace.v023_terminalize_bound_runtime(
              closed.graph_work_item_id,'cancelled',closed.failure_details
            );
          END LOOP;
        END $$;

        CREATE OR REPLACE FUNCTION workspace.v023_reconcile_graph_runtime()
        RETURNS jsonb LANGUAGE plpgsql AS $$
        DECLARE closed record; completed_work integer := 0; cancelled_work integer := 0;
                closed_run integer := 0; child_repairs integer := 0;
        BEGIN
          PERFORM pg_advisory_xact_lock(220005134);
          WITH repaired AS (
            UPDATE workspace.v022_graph_work_item work
               SET status='completed',lease_owner=NULL,lease_expires_at=NULL,
                   fencing_token=fencing_token+1,lease_generation=lease_generation+1,
                   updated_at=now()
             WHERE work.status='running' AND work.lease_expires_at<now()
               AND work.cancel_requested_at IS NULL
               AND (EXISTS (
                 SELECT 1 FROM aggregation.graph_run_aggregation_binding binding
                 JOIN aggregation.aggregation_run run
                   ON run.aggregation_run_id=binding.aggregation_run_id
                WHERE binding.graph_work_item_id=work.graph_work_item_id
                  AND run.status='completed'
                  AND EXISTS (SELECT 1 FROM aggregation.aggregation_run_output output
                               WHERE output.aggregation_run_id=run.aggregation_run_id)
               ) OR EXISTS (
                 SELECT 1 FROM processing.graph_run_node_binding binding
                 JOIN processing.node_run run ON run.node_run_id=binding.node_run_id
                 JOIN lineage.artifact artifact ON artifact.artifact_id=run.artifact_id
                WHERE binding.graph_work_item_id=work.graph_work_item_id
                  AND run.status='completed' AND artifact.status='published'
                  AND EXISTS (SELECT 1 FROM processing.node_run_output output
                               WHERE output.node_run_id=run.node_run_id)
               ))
            RETURNING 1
          ) SELECT count(*) INTO completed_work FROM repaired;
          FOR closed IN
            UPDATE workspace.v022_graph_work_item work
               SET status='cancelled',lease_owner=NULL,lease_expires_at=NULL,
                   cancel_requested_at=coalesce(cancel_requested_at,now()),
                   fencing_token=fencing_token+1,lease_generation=lease_generation+1,
                   failure_details=jsonb_build_object('reason','runtime_reconciler_no_live_consumer'),
                   updated_at=now()
             WHERE work.status IN ('queued','running')
               AND NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                                WHERE consumer.graph_work_item_id=work.graph_work_item_id
                                  AND consumer.released_at IS NULL)
            RETURNING work.graph_work_item_id,work.failure_details
          LOOP
            cancelled_work := cancelled_work+1;
            PERFORM workspace.v023_terminalize_bound_runtime(
              closed.graph_work_item_id,'cancelled',closed.failure_details
            );
          END LOOP;
          WITH repaired AS (
            UPDATE aggregation.aggregation_run run
               SET status=CASE WHEN work.status='completed' AND EXISTS (
                     SELECT 1 FROM aggregation.aggregation_run_output output
                      WHERE output.aggregation_run_id=run.aggregation_run_id)
                     THEN 'completed'
                   WHEN work.status IN ('cancelled','blocked_upstream_cancelled')
                     THEN 'cancelled' ELSE 'failed' END,
                   completed_at=now(),failure_details=CASE
                     WHEN work.status='completed' AND EXISTS (
                       SELECT 1 FROM aggregation.aggregation_run_output output
                        WHERE output.aggregation_run_id=run.aggregation_run_id)
                       THEN NULL ELSE jsonb_build_object(
                         'reason','runtime_reconciler_parent_terminal','work_status',work.status)
                     END
              FROM aggregation.graph_run_aggregation_binding binding
              JOIN workspace.v022_graph_work_item work
                ON work.graph_work_item_id=binding.graph_work_item_id
             WHERE binding.aggregation_run_id=run.aggregation_run_id
               AND run.status IN ('queued','running')
               AND work.status IN ('completed','failed','cancelled',
                                   'blocked_upstream_failed','blocked_upstream_cancelled')
            RETURNING 1
          ) SELECT count(*) INTO child_repairs FROM repaired;
          FOR closed IN
            SELECT run.graph_run_id FROM workspace.v022_graph_run run
             WHERE run.status IN ('planning','ready','running')
               AND NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                                WHERE consumer.graph_run_id=run.graph_run_id
                                  AND consumer.released_at IS NULL)
             FOR UPDATE OF run
          LOOP
            PERFORM workspace.v022_release_graph_run(closed.graph_run_id);
            closed_run := closed_run+1;
          END LOOP;
          UPDATE workspace.v022_graph_run run
             SET status=CASE WHEN EXISTS (
                   SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                   JOIN workspace.v022_graph_work_item work USING (graph_work_item_id)
                  WHERE consumer.graph_run_id=run.graph_run_id
                    AND work.status IN ('failed','blocked_upstream_failed')) THEN 'failed'
                 WHEN EXISTS (
                   SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                   JOIN workspace.v022_graph_work_item work USING (graph_work_item_id)
                  WHERE consumer.graph_run_id=run.graph_run_id
                    AND work.status IN ('cancelled','blocked_upstream_cancelled')) THEN 'cancelled'
                 ELSE 'completed' END,completed_at=now()
           WHERE run.status IN ('ready','running')
             AND EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                          WHERE consumer.graph_run_id=run.graph_run_id)
             AND NOT EXISTS (
               SELECT 1 FROM workspace.v022_graph_work_consumer consumer
               JOIN workspace.v022_graph_work_item work USING (graph_work_item_id)
              WHERE consumer.graph_run_id=run.graph_run_id
                AND work.status IN ('queued','running'));
          RETURN jsonb_build_object(
            'completed_work',completed_work,'cancelled_work',cancelled_work,
            'child_repairs',child_repairs,'closed_orphan_runs',closed_run
          );
        END $$;
        """
    )


def downgrade() -> None:
    raise RuntimeError("runtime reconciliation is intentionally irreversible")
