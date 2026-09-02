# ruff: noqa: E501
"""Require each Recommendation to use its exact current Product Dataset input.

Revision ID: 20260830_185_current_input
Revises: 20260829_184_round_invariants
"""

from alembic import op

revision = "20260830_185_current_input"
down_revision = "20260829_184_round_invariants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION product.validate_v023_recommendation_current_input()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE input_row record; current_input jsonb; expected_purpose text;
        BEGIN
          expected_purpose := CASE NEW.source_kind
            WHEN 'bootstrap_research' THEN 'bootstrap_research'
            ELSE 'prospective_oos'
          END;
          SELECT input.dataset_publication_id,input.dataset_gate_assessment_id,
                 input.input_end,input.decision_cutoff_at,input.inputs_available_at,
                 input.snapshot_document,session.session_date,
                 activation.dataset_channel_activation_id,
                 activation.channel_key AS activation_channel_key,
                 activation.dataset_publication_id AS activation_dataset_id,
                 activation.gate_assessment_id AS activation_gate_id,
                 activation.activated_at
            INTO input_row
            FROM product.v022_product_input_snapshot input
            JOIN product.v022_decision_schedule_session session
              ON session.decision_session_id=input.decision_session_id
            LEFT JOIN LATERAL (
              SELECT activation.*
                FROM lineage.artifact_dependency dependency
                JOIN data.v023_dataset_channel_activation activation
                  ON activation.activation_artifact_id=dependency.depends_on_artifact_id
                JOIN lineage.artifact activation_artifact
                  ON activation_artifact.artifact_id=activation.activation_artifact_id
                 AND activation_artifact.status='published'
               WHERE dependency.artifact_id=input.artifact_id
                 AND dependency.role='dataset_channel_activation'
               ORDER BY dependency.ordinal
               LIMIT 1
            ) activation ON true
           WHERE input.product_input_snapshot_id=NEW.source_product_input_snapshot_id;

          current_input := NEW.recommendation_document->'current_input';
          IF input_row.activation_channel_key IS DISTINCT FROM 'product_consumable' OR
             input_row.activation_dataset_id IS DISTINCT FROM input_row.dataset_publication_id OR
             input_row.activation_gate_id IS DISTINCT FROM input_row.dataset_gate_assessment_id OR
             input_row.input_end IS DISTINCT FROM NEW.decision_session OR
             input_row.session_date IS DISTINCT FROM NEW.decision_session OR
             input_row.decision_cutoff_at IS DISTINCT FROM NEW.decision_cutoff_at OR
             input_row.inputs_available_at > NEW.data_known_at OR
             input_row.activated_at > NEW.data_known_at OR
             input_row.snapshot_document->>'input_purpose' IS DISTINCT FROM expected_purpose OR
             input_row.snapshot_document->>'dataset_channel_activation_id' IS DISTINCT FROM
               input_row.dataset_channel_activation_id::text OR
             current_input->>'dataset_channel' IS DISTINCT FROM 'product_consumable' OR
             current_input->>'dataset_channel_activation_id' IS DISTINCT FROM
               input_row.dataset_channel_activation_id::text OR
             current_input->>'dataset_publication_id' IS DISTINCT FROM
               input_row.dataset_publication_id::text OR
             current_input->>'dataset_gate_assessment_id' IS DISTINCT FROM
               input_row.dataset_gate_assessment_id::text OR
             current_input->>'input_snapshot_id' IS DISTINCT FROM
               NEW.source_product_input_snapshot_id::text THEN
            RAISE EXCEPTION
              'Recommendation requires the exact current product_consumable input';
          END IF;
          RETURN NEW;
        END $$;

        CREATE TRIGGER trg_v023_recommendation_current_input
          BEFORE INSERT ON product.v023_product_recommendation
          FOR EACH ROW EXECUTE FUNCTION
            product.validate_v023_recommendation_current_input();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER trg_v023_recommendation_current_input
          ON product.v023_product_recommendation;
        DROP FUNCTION product.validate_v023_recommendation_current_input();
        """
    )
