"""Durable workflow tasks; source acquisition evidence remains in collection tables."""

from alembic import op

revision = "20260929_020_pipeline_tasks"
down_revision = "20260929_019_revision_identity"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE TABLE ops.pipeline_task (
 task_key text PRIMARY KEY, kind text NOT NULL CHECK(kind IN
('refresh','research','recommend','backtest')),
 subject text NOT NULL, input_fingerprint text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN
('pending','running','retry','completed')),
 attempts integer NOT NULL DEFAULT 0, fence bigint NOT NULL DEFAULT 0,
 next_attempt_at timestamptz NOT NULL DEFAULT now(), heartbeat_at timestamptz,
 started_at timestamptz, finished_at timestamptz, updated_at timestamptz NOT NULL
DEFAULT now(),
 result jsonb, failure_code text
);
CREATE INDEX pipeline_task_due ON ops.pipeline_task(state,next_attempt_at);
CREATE TABLE ops.pipeline_worker (
 worker_key text PRIMARY KEY, started_at timestamptz NOT NULL DEFAULT now(),
 heartbeat_at timestamptz NOT NULL DEFAULT now(), process_id integer NOT NULL,
 current_task text
);
CREATE TABLE product.rolling_backtest (
 task_key text PRIMARY KEY REFERENCES ops.pipeline_task(task_key),
 product_key text NOT NULL, product_version_id uuid NOT NULL REFERENCES
product.product_version,
 input_fingerprint text NOT NULL, coverage_start date NOT NULL, coverage_end date NOT
NULL,
 object_path text NOT NULL, content_hash text NOT NULL, created_at timestamptz NOT NULL
DEFAULT now(),
 CHECK(coverage_start<coverage_end)
);
""")


def downgrade():
    raise RuntimeError(
        "Retain workflow and research evidence; rollback through the preserved baseline"
    )
