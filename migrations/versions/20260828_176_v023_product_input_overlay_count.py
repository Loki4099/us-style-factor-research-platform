# ruff: noqa: E501
"""Validate Product input member coverage against resolved Dataset overlays.

Revision ID: 20260828_176_input_overlay_count
Revises: 20260828_175_activation_column
"""

from alembic import op

revision = "20260828_176_input_overlay_count"
down_revision = "20260828_175_activation_column"
branch_labels = None
depends_on = None


_OLD = """SELECT count(DISTINCT bar.session_date) INTO expected_observed
            FROM data.daily_bar bar
           WHERE bar.dataset_publication_id=input_row.dataset_publication_id
             AND bar.asset_id=expected_member.legacy_asset_id
             AND bar.session_date BETWEEN input_row.input_start AND input_row.input_end;"""

_NEW = """SELECT count(DISTINCT observed.session_date) INTO expected_observed
            FROM (
              SELECT direct.session_date
                FROM data.daily_bar direct
               WHERE direct.dataset_publication_id=input_row.dataset_publication_id
                 AND direct.asset_id=expected_member.legacy_asset_id
                 AND direct.session_date BETWEEN input_row.input_start AND input_row.input_end
              UNION ALL
              SELECT base.session_date
                FROM data.v023_dataset_overlay_binding binding
                JOIN data.daily_bar base
                  ON base.dataset_publication_id=binding.base_dataset_publication_id
                 AND base.asset_id=expected_member.legacy_asset_id
                 AND base.session_date BETWEEN input_row.input_start AND input_row.input_end
               WHERE binding.overlay_dataset_publication_id=input_row.dataset_publication_id
                 AND NOT EXISTS (
                   SELECT 1 FROM data.daily_bar replacement
                    WHERE replacement.dataset_publication_id=input_row.dataset_publication_id
                      AND replacement.asset_id=base.asset_id
                      AND replacement.session_date=base.session_date
                 )
            ) observed;"""


def _replace(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
                   'product.validate_v022_product_input_member()'::regprocedure
                 ) INTO definition;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected Product Input member count query is absent';
          END IF;
          definition := replace(
            definition,$source${source}$source$,$target${target}$target$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    _replace(_OLD, _NEW)


def downgrade() -> None:
    _replace(_NEW, _OLD)
