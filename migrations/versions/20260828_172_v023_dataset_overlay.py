# ruff: noqa: E501
"""Add compact append-only Dataset overlays for current stock revisions.

Revision ID: 20260828_172_dataset_overlay
Revises: 20260828_171_product_reco
"""

from alembic import op

revision = "20260828_172_dataset_overlay"
down_revision = "20260828_171_product_reco"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE data.v023_dataset_overlay_binding (
          overlay_dataset_publication_id uuid PRIMARY KEY
            REFERENCES data.dataset_publication(dataset_publication_id),
          base_dataset_publication_id uuid NOT NULL
            REFERENCES data.dataset_publication(dataset_publication_id),
          overlay_start date NOT NULL,
          binding_document jsonb NOT NULL,
          binding_fingerprint varchar(64) NOT NULL UNIQUE,
          created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (overlay_dataset_publication_id<>base_dataset_publication_id),
          CHECK (jsonb_typeof(binding_document)='object'),
          CHECK (binding_fingerprint ~ '^[0-9a-f]{64}$')
        );

        CREATE VIEW data.v023_resolved_daily_bar AS
        SELECT bar.*
          FROM data.daily_bar bar
         WHERE NOT EXISTS (
           SELECT 1 FROM data.v023_dataset_overlay_binding binding
            WHERE binding.overlay_dataset_publication_id=bar.dataset_publication_id
         )
        UNION ALL
        SELECT binding.overlay_dataset_publication_id AS dataset_publication_id,
               base.asset_id,base.session_date,base.open_raw,base.high_raw,base.low_raw,
               base.close_raw,base.adj_close,base.open_adj,base.high_adj,base.low_adj,
               base.close_adj,base.adjustment_factor,base.volume_raw
          FROM data.v023_dataset_overlay_binding binding
          JOIN data.daily_bar base
            ON base.dataset_publication_id=binding.base_dataset_publication_id
          LEFT JOIN data.daily_bar replacement
            ON replacement.dataset_publication_id=binding.overlay_dataset_publication_id
           AND replacement.asset_id=base.asset_id
           AND replacement.session_date=base.session_date
         WHERE replacement.dataset_publication_id IS NULL
        UNION ALL
        SELECT increment.*
          FROM data.v023_dataset_overlay_binding binding
          JOIN data.daily_bar increment
            ON increment.dataset_publication_id=binding.overlay_dataset_publication_id;
        """
    )


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS data.v023_resolved_daily_bar")
    op.execute("DROP TABLE IF EXISTS data.v023_dataset_overlay_binding")
