"""Publish immutable current Result interval diagnostics.

Revision ID: 20260828_170_result_intervals
Revises: 20260827_169_current_worker
"""

from alembic import op

revision = "20260828_170_result_intervals"
down_revision = "20260827_169_current_worker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE experiment.v023_result_interval_diagnostic (
          result_interval_diagnostic_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact,
          result_evidence_snapshot_id uuid NOT NULL UNIQUE
            REFERENCES experiment.v022_result_evidence_snapshot,
          source_result_artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact,
          portfolio_evaluation_data_context_id uuid NOT NULL
            REFERENCES experiment.v022_portfolio_evaluation_data_context,
          reserve_dataset_publication_id uuid NOT NULL
            REFERENCES data.dataset_publication,
          methodology_key varchar(160) NOT NULL
            CHECK (methodology_key='current-result-interval-carry-in-v1'),
          methodology_fingerprint varchar(64) NOT NULL
            CHECK (methodology_fingerprint ~ '^[0-9a-f]{64}$'),
          as_of_date date NOT NULL,
          diagnostic_fingerprint varchar(64) NOT NULL UNIQUE
            CHECK (diagnostic_fingerprint ~ '^[0-9a-f]{64}$'),
          diagnostic_document jsonb NOT NULL
            CHECK (jsonb_typeof(diagnostic_document)='object' AND
                   diagnostic_document<>'{}'::jsonb),
          created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE FUNCTION experiment.validate_v023_result_interval_diagnostic()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE frozen record;
        BEGIN
          PERFORM data.assert_artifact_draft(NEW.artifact_id);
          SELECT evidence.result_artifact_id,result.graph_work_item_id,
                 result.effective_end,spec.portfolio_evaluation_data_context_id,
                 context.reserve_dataset_publication_id
            INTO frozen
            FROM experiment.v022_result_evidence_snapshot evidence
            JOIN lineage.artifact evidence_artifact
              ON evidence_artifact.artifact_id=evidence.artifact_id
             AND evidence_artifact.status='published'
            JOIN experiment.v022_portfolio_cell_runtime_result result
              ON result.artifact_id=evidence.result_artifact_id
            JOIN lineage.artifact result_artifact
              ON result_artifact.artifact_id=result.artifact_id
             AND result_artifact.status='published'
            JOIN experiment.v022_portfolio_cell_work_spec spec
              ON spec.graph_work_item_id=result.graph_work_item_id
            JOIN experiment.v022_portfolio_evaluation_data_context context
              ON context.portfolio_evaluation_data_context_id=
                 spec.portfolio_evaluation_data_context_id
           WHERE evidence.result_evidence_snapshot_id=
                 NEW.result_evidence_snapshot_id;
          IF frozen.result_artifact_id IS DISTINCT FROM
               NEW.source_result_artifact_id OR
             frozen.portfolio_evaluation_data_context_id IS DISTINCT FROM
               NEW.portfolio_evaluation_data_context_id OR
             frozen.reserve_dataset_publication_id IS DISTINCT FROM
               NEW.reserve_dataset_publication_id OR
             frozen.effective_end IS DISTINCT FROM NEW.as_of_date THEN
            RAISE EXCEPTION
              'Result interval diagnostic is not bound to its exact frozen Result context';
          END IF;
          IF NEW.diagnostic_document->>'diagnostic_fingerprint' IS DISTINCT FROM
               NEW.diagnostic_fingerprint OR
             NEW.diagnostic_document->>'methodology_key' IS DISTINCT FROM
               NEW.methodology_key OR
             NEW.diagnostic_document->>'as_of_date' IS DISTINCT FROM
               NEW.as_of_date::text OR
             jsonb_array_length(NEW.diagnostic_document->'windows') <> 4 THEN
            RAISE EXCEPTION 'Result interval diagnostic document identity is invalid';
          END IF;
          RETURN NEW;
        END $$;

        CREATE TRIGGER trg_v023_result_interval_diagnostic_validate
          BEFORE INSERT ON experiment.v023_result_interval_diagnostic
          FOR EACH ROW
          EXECUTE FUNCTION experiment.validate_v023_result_interval_diagnostic();
        CREATE TRIGGER trg_v023_result_interval_diagnostic_immutable
          BEFORE UPDATE OR DELETE ON experiment.v023_result_interval_diagnostic
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM experiment.v023_result_interval_diagnostic) THEN
            RAISE EXCEPTION
              'Cannot downgrade published current Result interval diagnostics';
          END IF;
        END $$;
        DROP FUNCTION IF EXISTS
          experiment.validate_v023_result_interval_diagnostic() CASCADE;
        DROP TABLE experiment.v023_result_interval_diagnostic;
        """
    )
