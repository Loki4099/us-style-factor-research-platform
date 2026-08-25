"""Persist the canonical Aggregation v2 runtime document.

Revision ID: 20260825_153_v023_agg_v2_doc
Revises: 20260825_152_v023_agg_v2_bind
"""

from alembic import op

revision = "20260825_153_v023_agg_v2_doc"
down_revision = "20260825_152_v023_agg_v2_bind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE workspace.v023_compiled_aggregation_v2_binding
          ADD COLUMN aggregation_document jsonb NOT NULL,
          ADD CONSTRAINT ck_v023_aggregation_v2_document_schema CHECK (
            aggregation_document->>'schema_version'=
              'v0.23.compiled_aggregation_v2.v1'
          ),
          ADD CONSTRAINT ck_v023_aggregation_v2_document_fingerprint CHECK (
            aggregation_document->>'aggregation_fingerprint'=
              aggregation_fingerprint
            AND aggregation_document->>'feature_selection_fingerprint'=
              feature_selection_fingerprint
          ),
          ADD CONSTRAINT ck_v023_aggregation_v2_document_count CHECK (
            jsonb_array_length(aggregation_document->'ordered_definition_ids')=
              ordered_definition_count
          );
        """
    )


def downgrade() -> None:
    raise RuntimeError("v0.23 Aggregation v2 documents are append-only and cannot be downgraded")
