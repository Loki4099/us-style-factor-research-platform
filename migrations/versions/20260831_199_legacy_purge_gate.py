"""Permit explicit physical cleanup of unprotected legacy lifecycle history.

Revision ID: 20260831_199_legacy_purge_gate
Revises: 20260831_198_prod_super_stage
"""

from __future__ import annotations

from alembic import op

revision = "20260831_199_legacy_purge_gate"
down_revision = "20260831_198_prod_super_stage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(_function(allow_purge=True))


def downgrade() -> None:
    op.execute(_function(allow_purge=False))


def _function(*, allow_purge: bool) -> str:
    purge_branch = (
        """
            IF TG_OP = 'DELETE'
               AND current_setting('style_rotation.legacy_purge', true) =
                   'v0.23-legacy-purge' THEN
                RETURN OLD;
            END IF;
        """
        if allow_purge
        else ""
    )
    return f"""
        CREATE OR REPLACE FUNCTION product.allow_lifecycle_event_application()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            {purge_branch}
            IF TG_OP = 'UPDATE'
               AND OLD.applied_at IS NULL AND NEW.applied_at IS NOT NULL
               AND (to_jsonb(NEW) - 'applied_at') =
                   (to_jsonb(OLD) - 'applied_at') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION '% is append-only; % is not permitted',
                TG_TABLE_NAME, TG_OP USING ERRCODE = '55000';
        END $$;
    """
