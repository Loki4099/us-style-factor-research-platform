"""Persist terminal Suite planning failures.

Revision ID: 20260823_147_v023_suite_failure
Revises: 20260823_146_v023_payload_epoch
"""

from __future__ import annotations

from alembic import op

revision = "20260823_147_v023_suite_failure"
down_revision = "20260823_146_v023_payload_epoch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE experiment.v023_suite_runtime_planning_failure (
          suite_runtime_planning_failure_id uuid PRIMARY KEY,
          research_suite_id uuid NOT NULL
            REFERENCES experiment.v022_research_suite,
          attempt_ordinal integer NOT NULL CHECK (attempt_ordinal >= 0),
          failure_fingerprint char(64) NOT NULL UNIQUE
            CHECK (failure_fingerprint ~ '^[0-9a-f]{64}$'),
          worker_key varchar(160) NOT NULL CHECK (btrim(worker_key)<>''),
          executor_version varchar(120) NOT NULL CHECK (btrim(executor_version)<>''),
          failure_details jsonb NOT NULL
            CHECK (jsonb_typeof(failure_details)='object' AND failure_details<>'{}'::jsonb),
          failed_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (research_suite_id,attempt_ordinal)
        );
        CREATE INDEX ix_v023_suite_planning_failure_latest
          ON experiment.v023_suite_runtime_planning_failure
            (research_suite_id,attempt_ordinal DESC);
        CREATE TRIGGER trg_v023_suite_planning_failure_append_only
          BEFORE UPDATE OR DELETE
          ON experiment.v023_suite_runtime_planning_failure
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE experiment.v023_suite_runtime_planning_failure
        """
    )
