# ruff: noqa: E501
"""Correct the Product input activation Artifact column reference.

Revision ID: 20260828_175_activation_column
Revises: 20260828_174_input_activation
"""

from alembic import op

revision = "20260828_175_activation_column"
down_revision = "20260828_174_input_activation"
branch_labels = None
depends_on = None


def _replace(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
                   'product.validate_v022_product_input_snapshot()'::regprocedure
                 ) INTO definition;
          IF position($target${target}$target$ IN definition)>0 THEN
            RETURN;
          END IF;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected Product Input activation column is absent';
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
    _replace("activation.artifact_id", "activation.activation_artifact_id")


def downgrade() -> None:
    _replace("activation.activation_artifact_id", "activation.artifact_id")
