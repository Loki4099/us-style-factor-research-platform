"""Switch compiled Graph calculation binding to the current Intent key.

Revision ID: 20260827_168_current_intent
Revises: 20260827_167_v023_factor_calc
"""

from alembic import op

revision = "20260827_168_current_intent"
down_revision = "20260827_167_v023_factor_calc"
branch_labels = None
depends_on = None

_FUNCTION = "processing.validate_v022_compiled_context_calculation_binding()"


def _rename_graph_key(before: str, after: str) -> None:
    op.execute(
        f"""
        DO $$
        DECLARE function_definition text;
        BEGIN
          SELECT pg_get_functiondef('{_FUNCTION}'::regprocedure)
            INTO function_definition;
          IF position('{before}' IN function_definition) = 0 THEN
            RAISE EXCEPTION
              'Expected Graph Intent key {before} is absent from calculation binding';
          END IF;
          EXECUTE replace(function_definition, '{before}', '{after}');
        END $$;
        """
    )


def upgrade() -> None:
    _rename_graph_key("v023_feature_selection", "factor_selection")


def downgrade() -> None:
    _rename_graph_key("factor_selection", "v023_feature_selection")
