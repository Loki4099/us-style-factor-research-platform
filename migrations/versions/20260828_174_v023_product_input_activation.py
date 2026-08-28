# ruff: noqa: E501
"""Bind current Product inputs to their exact Product Dataset activation.

Revision ID: 20260828_174_input_activation
Revises: 20260828_173_overlay_perf
"""

from alembic import op

revision = "20260828_174_input_activation"
down_revision = "20260828_173_overlay_perf"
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
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected Product Input validator fragment is absent';
          END IF;
          definition := replace(
            definition,$source${source}$source$,$target${target}$target$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


_OLD_COUNT = "IF dependency_count<>6 OR"
_NEW_COUNT = "IF dependency_count NOT IN (6,7) OR"
_OLD_TAIL = "AND dependency.role='dataset_gate' AND dependency.ordinal=5) THEN"
_NEW_TAIL = """AND dependency.role='dataset_gate' AND dependency.ordinal=5) OR
             (dependency_count=7 AND NOT EXISTS (
               SELECT 1 FROM lineage.artifact_dependency dependency
               JOIN data.v023_dataset_channel_activation activation
                 ON activation.activation_artifact_id=
                    dependency.depends_on_artifact_id
               JOIN lineage.artifact activation_artifact
                 ON activation_artifact.artifact_id=
                    activation.activation_artifact_id
              WHERE dependency.artifact_id=NEW.artifact_id
                AND dependency.role='dataset_channel_activation'
                AND dependency.ordinal=6
                AND activation.dataset_publication_id=NEW.dataset_publication_id
                AND activation.gate_assessment_id=NEW.dataset_gate_assessment_id
                AND activation.channel_key='product_consumable'
                AND activation_artifact.status='published'
             )) THEN"""


def upgrade() -> None:
    _replace(_OLD_COUNT, _NEW_COUNT)
    _replace(_OLD_TAIL, _NEW_TAIL)


def downgrade() -> None:
    _replace(_NEW_TAIL, _OLD_TAIL)
    _replace(_NEW_COUNT, _OLD_COUNT)
