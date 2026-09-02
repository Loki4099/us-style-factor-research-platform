# ruff: noqa: E501
"""Accept the published stock overlay acquisition as Calculation source proof.

Revision ID: 20260828_182_source_proof
Revises: 20260828_181_ready_overlay
"""

from alembic import op

revision = "20260828_182_source_proof"
down_revision = "20260828_181_ready_overlay"
branch_labels = None
depends_on = None

_OLD_JOIN = """LEFT JOIN lineage.artifact_dependency import_dependency
                ON import_dependency.artifact_id=NEW.dataset_artifact_id
               AND import_dependency.depends_on_artifact_id=import_manifest.artifact_id
               AND import_dependency.role='external_import_manifest'"""

_NEW_JOIN = _OLD_JOIN + """
              LEFT JOIN lineage.artifact_dependency current_dependency
                ON current_dependency.artifact_id=NEW.dataset_artifact_id
               AND current_dependency.depends_on_artifact_id=item.value::uuid
               AND current_dependency.role='current_market_evidence'
              LEFT JOIN lineage.artifact current_artifact
                ON current_artifact.artifact_id=current_dependency.depends_on_artifact_id"""

_OLD_GUARD = """(import_manifest.external_import_manifest_id IS NOT NULL AND
                import_dependency.artifact_id IS NOT NULL AND
                import_artifact.status='published')"""

_NEW_GUARD = _OLD_GUARD + """ OR
               (current_dependency.artifact_id IS NOT NULL AND
                current_artifact.artifact_type='v023_stock_current_acquisition' AND
                current_artifact.status='published')"""


def _replace(pairs: tuple[tuple[str, str], ...]) -> None:
    definition_expression = "definition"
    for index, (source, target) in enumerate(pairs):
        definition_expression = (
            f"replace({definition_expression},$source{index}${source}$source{index}$,"
            f"$target{index}${target}$target{index}$)"
        )
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
            'processing.validate_v022_calculation_context()'::regprocedure
          ) INTO definition;
          definition := {definition_expression};
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    _replace(((_OLD_JOIN, _NEW_JOIN), (_OLD_GUARD, _NEW_GUARD)))


def downgrade() -> None:
    _replace(((_NEW_GUARD, _OLD_GUARD), (_NEW_JOIN, _OLD_JOIN)))
