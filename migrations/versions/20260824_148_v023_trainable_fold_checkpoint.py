"""Index durable, non-published trainable Fold checkpoints.

Revision ID: 20260824_148_v023_fold_ckpt
Revises: 20260823_147_v023_suite_failure
"""

from __future__ import annotations

from alembic import op

revision = "20260824_148_v023_fold_ckpt"
down_revision = "20260823_147_v023_suite_failure"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE aggregation.v023_trainable_fold_checkpoint (
          trainable_fold_checkpoint_id uuid PRIMARY KEY,
          graph_work_item_id uuid NOT NULL
            REFERENCES workspace.v022_graph_work_item,
          member_ordinal integer NOT NULL CHECK (member_ordinal >= 0),
          matrix_fingerprint char(64) NOT NULL
            CHECK (matrix_fingerprint ~ '^[0-9a-f]{64}$'),
          fold_ordinal integer NOT NULL CHECK (fold_ordinal >= 0),
          fold_fingerprint char(64) NOT NULL
            CHECK (fold_fingerprint ~ '^[0-9a-f]{64}$'),
          checkpoint_fingerprint char(64) NOT NULL
            CHECK (checkpoint_fingerprint ~ '^[0-9a-f]{64}$'),
          adapter_key varchar(160) NOT NULL CHECK (btrim(adapter_key)<>''),
          adapter_version varchar(160) NOT NULL CHECK (btrim(adapter_version)<>''),
          model_content_hash char(64) NOT NULL
            CHECK (model_content_hash ~ '^[0-9a-f]{64}$'),
          model_storage_uri text NOT NULL,
          model_byte_size bigint NOT NULL CHECK (model_byte_size > 0),
          model_row_count bigint NOT NULL CHECK (model_row_count > 0),
          model_statistics jsonb NOT NULL CHECK (jsonb_typeof(model_statistics)='object'),
          prediction_content_hash char(64) NOT NULL
            CHECK (prediction_content_hash ~ '^[0-9a-f]{64}$'),
          prediction_storage_uri text NOT NULL,
          prediction_byte_size bigint NOT NULL CHECK (prediction_byte_size > 0),
          prediction_row_count bigint NOT NULL CHECK (prediction_row_count > 0),
          prediction_statistics jsonb NOT NULL
            CHECK (jsonb_typeof(prediction_statistics)='object'),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (graph_work_item_id,member_ordinal,matrix_fingerprint,fold_ordinal)
        );
        CREATE INDEX ix_v023_trainable_fold_checkpoint_resume
          ON aggregation.v023_trainable_fold_checkpoint
            (graph_work_item_id,member_ordinal,matrix_fingerprint,fold_ordinal);
        CREATE TRIGGER trg_v023_trainable_fold_checkpoint_append_only
          BEFORE UPDATE OR DELETE
          ON aggregation.v023_trainable_fold_checkpoint
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE aggregation.v023_trainable_fold_checkpoint")
