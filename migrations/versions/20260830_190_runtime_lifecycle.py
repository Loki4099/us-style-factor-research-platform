# ruff: noqa: E501
"""Close Graph Work and Aggregation lifecycle gaps.

Revision ID: 20260830_190_runtime_lifecycle
Revises: 20260830_189_product_payload
"""

from alembic import op

revision = "20260830_190_runtime_lifecycle"
down_revision = "20260830_189_product_payload"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        ALTER TABLE aggregation.aggregation_run
          DROP CONSTRAINT aggregation_run_status_check;
        ALTER TABLE aggregation.aggregation_run
          ALTER COLUMN started_at DROP NOT NULL;
        ALTER TABLE aggregation.aggregation_run
          ADD CONSTRAINT aggregation_run_status_check
          CHECK (status IN ('queued','running','completed','failed','cancelled','invalidated'));

        CREATE OR REPLACE FUNCTION aggregation.protect_v022_aggregation_run_identity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' OR
             NEW.aggregation_run_id IS DISTINCT FROM OLD.aggregation_run_id OR
             NEW.artifact_id IS DISTINCT FROM OLD.artifact_id OR
             NEW.aggregation_version_id IS DISTINCT FROM OLD.aggregation_version_id OR
             NEW.parameter_preset_version_id IS DISTINCT FROM OLD.parameter_preset_version_id OR
             NEW.execution_fingerprint IS DISTINCT FROM OLD.execution_fingerprint OR
             NEW.resolved_parameters IS DISTINCT FROM OLD.resolved_parameters OR
             NEW.executor_version IS DISTINCT FROM OLD.executor_version OR
             NEW.environment_fingerprint IS DISTINCT FROM OLD.environment_fingerprint OR
             NEW.created_at IS DISTINCT FROM OLD.created_at OR NOT (
               OLD.status='queued' AND NEW.status='running' AND
                 OLD.started_at IS NULL AND NEW.started_at IS NOT NULL AND
                 NEW.completed_at IS NULL AND NEW.invalidated_at IS NULL AND
                 NEW.failure_details IS NULL OR
               OLD.status='queued' AND NEW.status IN ('failed','cancelled') AND
                 NEW.started_at IS NULL AND NEW.completed_at IS NOT NULL AND
                 NEW.invalidated_at IS NULL OR
               OLD.status='running' AND NEW.status='completed' AND
                 NEW.started_at IS NOT DISTINCT FROM OLD.started_at AND
                 NEW.completed_at IS NOT NULL AND NEW.invalidated_at IS NULL AND
                 NEW.failure_details IS NULL OR
               OLD.status='running' AND NEW.status IN ('failed','cancelled') AND
                 NEW.started_at IS NOT DISTINCT FROM OLD.started_at AND
                 NEW.completed_at IS NOT NULL AND NEW.invalidated_at IS NULL OR
               OLD.status='completed' AND NEW.status='invalidated' AND
                 NEW.started_at IS NOT DISTINCT FROM OLD.started_at AND
                 NEW.completed_at IS NOT DISTINCT FROM OLD.completed_at AND
                 NEW.invalidated_at IS NOT NULL AND
                 NEW.failure_details IS NOT DISTINCT FROM OLD.failure_details
             ) THEN
            RAISE EXCEPTION 'Aggregation Run identity is immutable or status transition is invalid';
          END IF;
          RETURN NEW;
        END $$;

        CREATE OR REPLACE FUNCTION workspace.v022_claim_graph_work(
          run_id uuid, worker_key varchar, lease_seconds integer
        ) RETURNS TABLE (graph_work_item_id uuid, fencing_token bigint, work_kind varchar)
        LANGUAGE plpgsql AS $$
        DECLARE claimed uuid;
        BEGIN
          IF lease_seconds < 1 THEN RAISE EXCEPTION 'lease_seconds must be positive'; END IF;
          SELECT item.graph_work_item_id INTO claimed
            FROM workspace.v022_graph_work_item item
            JOIN workspace.v022_graph_work_consumer consumer
              ON consumer.graph_work_item_id=item.graph_work_item_id
            JOIN workspace.v022_graph_run run ON run.graph_run_id=consumer.graph_run_id
           WHERE consumer.graph_run_id=run_id AND consumer.released_at IS NULL
             AND run.status IN ('ready','running') AND run.cancel_requested_at IS NULL
             AND (item.status='queued' OR
                  (item.status='running' AND item.lease_expires_at<now()))
             AND item.cancel_requested_at IS NULL
             AND NOT EXISTS (
               SELECT 1 FROM workspace.v022_graph_work_dependency dependency
               JOIN workspace.v022_graph_work_item upstream
                 ON upstream.graph_work_item_id=dependency.upstream_work_item_id
               WHERE dependency.downstream_work_item_id=item.graph_work_item_id
                 AND dependency.dependency_kind='required'
                 AND upstream.status NOT IN ('completed','reused'))
           ORDER BY item.priority,item.created_at,item.graph_work_item_id
           FOR UPDATE OF item SKIP LOCKED LIMIT 1;
          IF claimed IS NULL THEN RETURN; END IF;
          UPDATE workspace.v022_graph_work_item AS claimed_item
             SET status='running',lease_owner=worker_key,
                 lease_expires_at=now()+make_interval(secs=>lease_seconds),
                 lease_generation=claimed_item.lease_generation+1,
                 fencing_token=claimed_item.fencing_token+1,
                 attempt_count=claimed_item.attempt_count+1,updated_at=now()
           WHERE claimed_item.graph_work_item_id=claimed
          RETURNING claimed_item.graph_work_item_id,claimed_item.fencing_token,
                    claimed_item.work_kind
               INTO graph_work_item_id,fencing_token,work_kind;
          UPDATE aggregation.aggregation_run aggregation_run
             SET status='running',started_at=now()
            FROM aggregation.graph_run_aggregation_binding binding
           WHERE binding.graph_work_item_id=claimed
             AND binding.aggregation_run_id=aggregation_run.aggregation_run_id
             AND aggregation_run.status='queued';
          UPDATE workspace.v022_graph_run SET status='running',
                 started_at=coalesce(started_at,now())
           WHERE workspace.v022_graph_run.graph_run_id=run_id AND status='ready';
          RETURN NEXT;
        END $$;

        CREATE OR REPLACE FUNCTION workspace.v023_terminalize_bound_runtime(
          item_id uuid, terminal_status varchar, details jsonb
        ) RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
          IF terminal_status NOT IN ('failed','cancelled') THEN RETURN; END IF;
          UPDATE aggregation.aggregation_run aggregation_run
             SET status=terminal_status,completed_at=now(),failure_details=details
            FROM aggregation.graph_run_aggregation_binding binding
           WHERE binding.graph_work_item_id=item_id
             AND binding.aggregation_run_id=aggregation_run.aggregation_run_id
             AND aggregation_run.status IN ('queued','running');
          UPDATE processing.node_run node_run
             SET status=terminal_status,completed_at=now(),failure_details=details
            FROM processing.graph_run_node_binding binding
           WHERE binding.graph_work_item_id=item_id
             AND binding.node_run_id=node_run.node_run_id
             AND node_run.status='running';
        END $$;

        CREATE OR REPLACE FUNCTION workspace.v022_finish_graph_work(
          item_id uuid,worker_key varchar,expected_fence bigint,
          terminal_status varchar,details jsonb
        ) RETURNS void LANGUAGE plpgsql AS $$
        DECLARE current_run uuid; upstream_status varchar;
        BEGIN
          IF terminal_status NOT IN ('completed','failed','cancelled') THEN
            RAISE EXCEPTION 'invalid terminal work status';
          END IF;
          IF terminal_status='completed' AND EXISTS (
            SELECT 1 FROM workspace.v022_graph_work_item
             WHERE graph_work_item_id=item_id AND cancel_requested_at IS NOT NULL
          ) THEN RAISE EXCEPTION 'cancelled graph work cannot publish completion'; END IF;
          IF terminal_status='completed' AND EXISTS (
            SELECT 1 FROM aggregation.graph_run_aggregation_binding binding
            JOIN aggregation.aggregation_run run
              ON run.aggregation_run_id=binding.aggregation_run_id
             WHERE binding.graph_work_item_id=item_id AND run.status<>'completed'
          ) THEN RAISE EXCEPTION 'aggregation work cannot complete before its bound run'; END IF;
          UPDATE workspace.v022_graph_work_item
             SET status=terminal_status,lease_owner=NULL,lease_expires_at=NULL,
                 failure_details=details,updated_at=now()
           WHERE graph_work_item_id=item_id AND status='running'
             AND lease_owner=worker_key AND fencing_token=expected_fence
             AND lease_expires_at>=now();
          IF NOT FOUND THEN RAISE EXCEPTION 'stale or invalid graph work fencing token'; END IF;
          PERFORM workspace.v023_terminalize_bound_runtime(item_id,terminal_status,details);
          IF terminal_status IN ('failed','cancelled') THEN
            WITH RECURSIVE affected(id) AS (
              SELECT downstream_work_item_id FROM workspace.v022_graph_work_dependency
               WHERE upstream_work_item_id=item_id AND dependency_kind='required'
              UNION
              SELECT dependency.downstream_work_item_id
                FROM workspace.v022_graph_work_dependency dependency
                JOIN affected ON affected.id=dependency.upstream_work_item_id
               WHERE dependency.dependency_kind='required'
            )
            UPDATE workspace.v022_graph_work_item target
               SET status=CASE terminal_status WHEN 'failed' THEN
                     'blocked_upstream_failed' ELSE 'blocked_upstream_cancelled' END,
                   failure_details=jsonb_build_object('upstream_work_item_id',item_id),
                   updated_at=now()
             WHERE target.graph_work_item_id IN (SELECT id FROM affected)
               AND target.status='queued';
            FOR current_run,upstream_status IN
              WITH RECURSIVE affected(id) AS (
                SELECT downstream_work_item_id
                  FROM workspace.v022_graph_work_dependency
                 WHERE upstream_work_item_id=item_id AND dependency_kind='required'
                UNION
                SELECT dependency.downstream_work_item_id
                  FROM workspace.v022_graph_work_dependency dependency
                  JOIN affected ON affected.id=dependency.upstream_work_item_id
                 WHERE dependency.dependency_kind='required'
              )
              SELECT work.graph_work_item_id,work.status
                FROM workspace.v022_graph_work_item work
                JOIN affected ON affected.id=work.graph_work_item_id
               WHERE work.status IN ('blocked_upstream_failed','blocked_upstream_cancelled')
            LOOP
              PERFORM workspace.v023_terminalize_bound_runtime(
                current_run,
                CASE WHEN upstream_status='blocked_upstream_failed'
                     THEN 'failed' ELSE 'cancelled' END,
                jsonb_build_object('upstream_work_item_id',item_id)
              );
            END LOOP;
          END IF;
          FOR current_run IN
            SELECT graph_run_id FROM workspace.v022_graph_work_consumer
             WHERE graph_work_item_id=item_id
          LOOP
            SELECT status INTO upstream_status FROM workspace.v022_graph_work_item
             WHERE graph_work_item_id IN (
               SELECT graph_work_item_id FROM workspace.v022_graph_work_consumer
                WHERE graph_run_id=current_run)
               AND status IN ('failed','cancelled','blocked_upstream_failed','blocked_upstream_cancelled')
             LIMIT 1;
            IF upstream_status IS NOT NULL THEN
              UPDATE workspace.v022_graph_run SET
                status=CASE WHEN upstream_status IN ('cancelled','blocked_upstream_cancelled')
                            THEN 'cancelled' ELSE 'failed' END,
                completed_at=now(),failure_details=jsonb_build_object('work_status',upstream_status)
               WHERE graph_run_id=current_run AND status IN ('ready','running');
            ELSIF NOT EXISTS (
              SELECT 1 FROM workspace.v022_graph_work_item work
              JOIN workspace.v022_graph_work_consumer consumer
                ON consumer.graph_work_item_id=work.graph_work_item_id
               WHERE consumer.graph_run_id=current_run
                 AND work.status NOT IN ('completed','reused')) THEN
              UPDATE workspace.v022_graph_run SET status='completed',completed_at=now()
               WHERE graph_run_id=current_run AND status IN ('ready','running');
            END IF;
          END LOOP;
        END $$;

        CREATE OR REPLACE FUNCTION workspace.v022_release_graph_run(run_id uuid)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE closed record;
        BEGIN
          PERFORM 1 FROM workspace.v022_graph_run WHERE graph_run_id=run_id FOR UPDATE;
          IF NOT FOUND THEN RAISE EXCEPTION 'graph run not found'; END IF;
          UPDATE workspace.v022_graph_run SET cancel_requested_at=coalesce(cancel_requested_at,now()),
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
               AND (
                 EXISTS (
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
                 )
               )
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
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_consumer consumer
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
               SET status=CASE
                     WHEN work.status='completed' AND EXISTS (
                       SELECT 1 FROM aggregation.aggregation_run_output output
                        WHERE output.aggregation_run_id=run.aggregation_run_id)
                       THEN 'completed'
                     WHEN work.status IN ('cancelled','blocked_upstream_cancelled')
                       THEN 'cancelled' ELSE 'failed' END,
                   completed_at=now(),
                   failure_details=CASE
                     WHEN work.status='completed' AND EXISTS (
                       SELECT 1 FROM aggregation.aggregation_run_output output
                        WHERE output.aggregation_run_id=run.aggregation_run_id)
                       THEN NULL
                     ELSE jsonb_build_object('reason','runtime_reconciler_parent_terminal',
                                             'work_status',work.status) END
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
               AND NOT EXISTS (
                 SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                  WHERE consumer.graph_run_id=run.graph_run_id
                    AND consumer.released_at IS NULL)
             FOR UPDATE OF run
          LOOP
            PERFORM workspace.v022_release_graph_run(closed.graph_run_id);
            closed_run := closed_run+1;
          END LOOP;

          UPDATE workspace.v022_graph_run run
             SET status=CASE
                   WHEN EXISTS (
                     SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                     JOIN workspace.v022_graph_work_item work
                       ON work.graph_work_item_id=consumer.graph_work_item_id
                    WHERE consumer.graph_run_id=run.graph_run_id
                      AND work.status IN ('failed','blocked_upstream_failed')) THEN 'failed'
                   WHEN EXISTS (
                     SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                     JOIN workspace.v022_graph_work_item work
                       ON work.graph_work_item_id=consumer.graph_work_item_id
                    WHERE consumer.graph_run_id=run.graph_run_id
                      AND work.status IN ('cancelled','blocked_upstream_cancelled')) THEN 'cancelled'
                   ELSE 'completed' END,
                 completed_at=now()
           WHERE run.status IN ('ready','running')
             AND EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                          WHERE consumer.graph_run_id=run.graph_run_id)
             AND NOT EXISTS (
               SELECT 1 FROM workspace.v022_graph_work_consumer consumer
               JOIN workspace.v022_graph_work_item work
                 ON work.graph_work_item_id=consumer.graph_work_item_id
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
    raise RuntimeError("runtime lifecycle migration is intentionally irreversible")
