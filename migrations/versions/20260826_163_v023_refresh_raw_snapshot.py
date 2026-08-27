"""Persist exact v0.23 daily refresh raw responses.

Revision ID: 20260826_163_v023_refresh_raw
Revises: 20260826_162_v023_refresh_diag
"""

from __future__ import annotations

from alembic import op

revision = "20260826_163_v023_refresh_raw"
down_revision = "20260826_162_v023_refresh_diag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE data.v023_refresh_raw_snapshot (
          refresh_raw_snapshot_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          data_refresh_run_id uuid NOT NULL
            REFERENCES ops.v023_data_refresh_run(data_refresh_run_id),
          subject_key text NOT NULL,
          provider_key text NOT NULL,
          provider_symbol text NOT NULL,
          request_fingerprint text NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
          payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
          storage_uri text NOT NULL,
          byte_count bigint NOT NULL CHECK (byte_count > 0),
          requested_at timestamptz NOT NULL,
          fetched_at timestamptz NOT NULL,
          as_of_at timestamptz NOT NULL,
          parser_version text NOT NULL,
          response_metadata jsonb NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (data_refresh_run_id,subject_key,request_fingerprint),
          CHECK (requested_at <= fetched_at)
        );
        CREATE INDEX ix_v023_refresh_raw_subject_time
          ON data.v023_refresh_raw_snapshot(subject_key,fetched_at DESC);
        CREATE TRIGGER trg_v023_refresh_raw_snapshot_append_only
          BEFORE UPDATE OR DELETE ON data.v023_refresh_raw_snapshot
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE data.v023_refresh_raw_snapshot")
