# ruff: noqa: E501
"""Make compact Dataset overlay reads date-prunable.

Revision ID: 20260828_173_overlay_perf
Revises: 20260828_172_dataset_overlay
"""

from alembic import op

revision = "20260828_173_overlay_perf"
down_revision = "20260828_172_dataset_overlay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DROP VIEW data.v023_resolved_daily_bar;
        CREATE INDEX ix_v023_dataset_overlay_binding_base
          ON data.v023_dataset_overlay_binding(base_dataset_publication_id);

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
           AND base.session_date<binding.overlay_start
        UNION ALL
        SELECT binding.overlay_dataset_publication_id AS dataset_publication_id,
               base.asset_id,base.session_date,base.open_raw,base.high_raw,base.low_raw,
               base.close_raw,base.adj_close,base.open_adj,base.high_adj,base.low_adj,
               base.close_adj,base.adjustment_factor,base.volume_raw
          FROM data.v023_dataset_overlay_binding binding
          JOIN data.daily_bar base
            ON base.dataset_publication_id=binding.base_dataset_publication_id
           AND base.session_date>=binding.overlay_start
         WHERE NOT EXISTS (
           SELECT 1 FROM data.daily_bar replacement
            WHERE replacement.dataset_publication_id=
                  binding.overlay_dataset_publication_id
              AND replacement.asset_id=base.asset_id
              AND replacement.session_date=base.session_date
         )
        UNION ALL
        SELECT increment.*
          FROM data.v023_dataset_overlay_binding binding
          JOIN data.daily_bar increment
            ON increment.dataset_publication_id=binding.overlay_dataset_publication_id;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP VIEW data.v023_resolved_daily_bar;
        DROP INDEX data.ix_v023_dataset_overlay_binding_base;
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
