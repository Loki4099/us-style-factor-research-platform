"""Add an exact asset-domain projection for v0.23 cohort admission.

Revision ID: 20260823_143_v023_etf_context
Revises: 20260821_142_asset_export
"""

from __future__ import annotations

from alembic import op

revision = "20260823_143_v023_etf_context"
down_revision = "20260821_142_asset_export"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION workspace.v023_asset_context_class(document jsonb)
        RETURNS varchar LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
          SELECT CASE
            WHEN document->>'selection_group'='fund' THEN 'etf'
            WHEN document->>'selection_group'='stock' THEN 'large_cap'
            WHEN jsonb_typeof(document->'members')='array'
             AND jsonb_array_length(document->'members')>0
             AND NOT EXISTS (
               SELECT 1 FROM jsonb_array_elements(document->'members') member
                WHERE coalesce(member->>'instrument_type','') !~*
                      '(ETF|ETP|exchange.traded|fund|trust)'
             ) THEN 'etf'
            WHEN jsonb_typeof(document->'members')='array'
             AND jsonb_array_length(document->'members')>0
             AND NOT EXISTS (
               SELECT 1 FROM jsonb_array_elements(document->'members') member
                WHERE coalesce(member->>'instrument_type','') !~*
                      '(common stock|ADR)'
             ) THEN 'large_cap'
            ELSE 'other'
          END
        $$;

        ALTER TABLE workspace.v022_compiled_execution_data_context
          ADD COLUMN asset_context_class varchar(24)
          GENERATED ALWAYS AS (
            workspace.v023_asset_context_class(asset_context_document)
          ) STORED NOT NULL,
          ADD CONSTRAINT ck_v023_execution_asset_context_class CHECK (
            asset_context_class IN ('etf','large_cap','other')
          );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (
            SELECT 1 FROM workspace.v022_compiled_execution_data_context
             WHERE created_at >= TIMESTAMPTZ '2026-08-23 00:00:00+00'
          ) THEN
            RAISE EXCEPTION 'Cannot downgrade with v0.23 classified Execution Contexts';
          END IF;
        END $$;
        ALTER TABLE workspace.v022_compiled_execution_data_context
          DROP CONSTRAINT ck_v023_execution_asset_context_class,
          DROP COLUMN asset_context_class;
        DROP FUNCTION workspace.v023_asset_context_class(jsonb);
        """
    )
