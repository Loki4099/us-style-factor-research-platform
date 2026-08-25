"""Add targeted Payload damage and Processing attempt evidence.

Revision ID: 20260823_146_v023_payload_epoch
Revises: 20260823_145_v023_exec_coverage
"""

from __future__ import annotations

from alembic import op

revision = "20260823_146_v023_payload_epoch"
down_revision = "20260823_145_v023_exec_coverage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ops.v023_payload_invalidation_event (
          payload_invalidation_event_id uuid PRIMARY KEY,
          payload_manifest_id uuid NOT NULL REFERENCES data.payload_manifest,
          payload_partition_id uuid NOT NULL REFERENCES data.payload_partition,
          payload_object_id uuid NOT NULL REFERENCES data.payload_object,
          partition_key_hash char(64) NOT NULL
            CHECK (partition_key_hash ~ '^[0-9a-f]{64}$'),
          failure_kind varchar(32) NOT NULL
            CHECK (failure_kind IN ('missing','unreadable','corrupt','metadata_unavailable')),
          expected_content_hash char(64) NOT NULL
            CHECK (expected_content_hash ~ '^[0-9a-f]{64}$'),
          expected_byte_size bigint NOT NULL CHECK (expected_byte_size >= 0),
          observed_content_hash char(64) NULL
            CHECK (observed_content_hash IS NULL OR observed_content_hash ~ '^[0-9a-f]{64}$'),
          observed_byte_size bigint NULL
            CHECK (observed_byte_size IS NULL OR observed_byte_size >= 0),
          invalidation_fingerprint char(64) NOT NULL UNIQUE
            CHECK (invalidation_fingerprint ~ '^[0-9a-f]{64}$'),
          detected_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (payload_manifest_id,payload_partition_id,invalidation_fingerprint)
        );
        CREATE INDEX ix_v023_payload_invalidation_manifest
          ON ops.v023_payload_invalidation_event
            (payload_manifest_id,partition_key_hash,detected_at);

        CREATE TABLE processing.v023_node_execution_attempt (
          node_run_id uuid PRIMARY KEY REFERENCES processing.node_run,
          base_execution_fingerprint char(64) NOT NULL
            CHECK (base_execution_fingerprint ~ '^[0-9a-f]{64}$'),
          damage_generation_identity char(64) NOT NULL
            CHECK (damage_generation_identity ~ '^[0-9a-f]{64}$'),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (base_execution_fingerprint,damage_generation_identity)
        );
        CREATE INDEX ix_v023_node_attempt_base
          ON processing.v023_node_execution_attempt (base_execution_fingerprint);

        CREATE TRIGGER trg_v023_payload_invalidation_append_only
          BEFORE UPDATE OR DELETE ON ops.v023_payload_invalidation_event
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        CREATE TRIGGER trg_v023_node_execution_attempt_append_only
          BEFORE UPDATE OR DELETE ON processing.v023_node_execution_attempt
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE processing.v023_node_execution_attempt;
        DROP TABLE ops.v023_payload_invalidation_event;
        """
    )
