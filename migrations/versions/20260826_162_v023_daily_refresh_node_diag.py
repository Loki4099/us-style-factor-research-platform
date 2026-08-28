# ruff: noqa: E501
"""Add v0.23 daily refresh and processing-node diagnostic ledgers.

Revision ID: 20260826_162_v023_refresh_diag
Revises: 20260826_161_v023_p00_defense
"""

from __future__ import annotations

from alembic import op

revision = "20260826_162_v023_refresh_diag"
down_revision = "20260826_161_v023_p00_defense"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE data.v023_refresh_scope_snapshot (
          refresh_scope_snapshot_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          dataset_key text NOT NULL,
          scope_fingerprint text NOT NULL UNIQUE CHECK (scope_fingerprint ~ '^[0-9a-f]{64}$'),
          snapshot_document jsonb NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE ops.v023_data_refresh_run (
          data_refresh_run_id uuid PRIMARY KEY,
          refresh_scope_snapshot_id uuid NOT NULL REFERENCES data.v023_refresh_scope_snapshot(refresh_scope_snapshot_id),
          target_session date NOT NULL,
          cycle_fingerprint text NOT NULL CHECK (cycle_fingerprint ~ '^[0-9a-f]{64}$'),
          generation_fingerprint text NOT NULL UNIQUE CHECK (generation_fingerprint ~ '^[0-9a-f]{64}$'),
          refresh_mode text NOT NULL CHECK (refresh_mode IN ('normal','late_revision','reconciliation','backfill')),
          generation_ordinal integer NOT NULL CHECK (generation_ordinal >= 1),
          parent_revision_fingerprint text CHECK (parent_revision_fingerprint IS NULL OR parent_revision_fingerprint ~ '^[0-9a-f]{64}$'),
          status text NOT NULL CHECK (status IN ('planned','acquiring','cleaning','quality','gating','activating','product_refresh','completed','failed')),
          requested_at timestamptz NOT NULL,
          fetched_at timestamptz,
          as_of_at timestamptz,
          published_at timestamptz,
          lease_owner text,
          lease_expires_at timestamptz,
          first_root_cause_code text,
          first_root_cause_message text,
          candidate_revision_manifest_id uuid,
          gate_assessment_id uuid,
          activation_event_id uuid,
          product_refresh_result jsonb,
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (cycle_fingerprint, generation_ordinal),
          CHECK ((lease_owner IS NULL) = (lease_expires_at IS NULL))
        );
        CREATE INDEX ix_v023_data_refresh_run_status_session
          ON ops.v023_data_refresh_run(status,target_session);

        CREATE TABLE ops.v023_data_refresh_attempt (
          data_refresh_attempt_id uuid PRIMARY KEY,
          data_refresh_run_id uuid NOT NULL REFERENCES ops.v023_data_refresh_run(data_refresh_run_id),
          subject_key text NOT NULL,
          provider_symbol text NOT NULL,
          attempt_number integer NOT NULL CHECK (attempt_number >= 1),
          status text NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
          retryable boolean NOT NULL DEFAULT false,
          next_retry_at timestamptz,
          checkpoint_document jsonb NOT NULL DEFAULT '{}'::jsonb,
          error_code text,
          error_message text,
          started_at timestamptz,
          completed_at timestamptz,
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (data_refresh_run_id,subject_key,provider_symbol,attempt_number)
        );

        CREATE TABLE ops.v023_data_refresh_event (
          data_refresh_event_id uuid PRIMARY KEY,
          data_refresh_run_id uuid NOT NULL REFERENCES ops.v023_data_refresh_run(data_refresh_run_id),
          sequence_number integer NOT NULL CHECK (sequence_number >= 1),
          stage text NOT NULL,
          event_type text NOT NULL,
          severity text NOT NULL CHECK (severity IN ('info','warning','error')),
          details jsonb NOT NULL DEFAULT '{}'::jsonb,
          occurred_at timestamptz NOT NULL,
          UNIQUE (data_refresh_run_id,sequence_number)
        );

        CREATE TABLE data.v023_dataset_revision_manifest (
          dataset_revision_manifest_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          data_refresh_run_id uuid NOT NULL UNIQUE REFERENCES ops.v023_data_refresh_run(data_refresh_run_id),
          dataset_key text NOT NULL,
          parent_dataset_revision_manifest_id uuid REFERENCES data.v023_dataset_revision_manifest(dataset_revision_manifest_id),
          revision_fingerprint text NOT NULL UNIQUE CHECK (revision_fingerprint ~ '^[0-9a-f]{64}$'),
          coverage_start date NOT NULL,
          coverage_end date NOT NULL,
          row_count bigint NOT NULL CHECK (row_count >= 0),
          manifest_document jsonb NOT NULL,
          quality_status text NOT NULL CHECK (quality_status IN ('pending','passed','warning','blocked','failed')),
          created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (coverage_start <= coverage_end)
        );

        ALTER TABLE ops.v023_data_refresh_run
          ADD CONSTRAINT fk_v023_refresh_candidate_manifest
          FOREIGN KEY (candidate_revision_manifest_id)
          REFERENCES data.v023_dataset_revision_manifest(dataset_revision_manifest_id);

        CREATE TABLE data.v023_dataset_revision_partition (
          dataset_revision_partition_id uuid PRIMARY KEY,
          dataset_revision_manifest_id uuid NOT NULL REFERENCES data.v023_dataset_revision_manifest(dataset_revision_manifest_id),
          partition_key text NOT NULL,
          asset_domain text NOT NULL,
          calendar_year integer NOT NULL,
          asset_bucket integer NOT NULL CHECK (asset_bucket >= 0),
          payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
          relative_path text NOT NULL,
          row_count bigint NOT NULL CHECK (row_count >= 0),
          byte_count bigint NOT NULL CHECK (byte_count >= 0),
          coverage_start date NOT NULL,
          coverage_end date NOT NULL,
          source_identity_document jsonb NOT NULL,
          UNIQUE (dataset_revision_manifest_id,partition_key),
          CHECK (coverage_start <= coverage_end)
        );
        CREATE INDEX ix_v023_revision_partition_payload
          ON data.v023_dataset_revision_partition(payload_hash);

        CREATE TABLE data.v023_dataset_channel_activation (
          dataset_channel_activation_id uuid PRIMARY KEY,
          dataset_key text NOT NULL,
          channel_key text NOT NULL CHECK (channel_key IN ('logical_current','research_consumable','product_consumable','export_consumable')),
          sequence_number bigint NOT NULL CHECK (sequence_number >= 1),
          prior_dataset_revision_manifest_id uuid REFERENCES data.v023_dataset_revision_manifest(dataset_revision_manifest_id),
          dataset_revision_manifest_id uuid NOT NULL REFERENCES data.v023_dataset_revision_manifest(dataset_revision_manifest_id),
          dataset_publication_id uuid REFERENCES data.dataset_publication(dataset_publication_id),
          gate_assessment_id uuid,
          activation_artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          activated_at timestamptz NOT NULL,
          reason text NOT NULL,
          UNIQUE (dataset_key,channel_key,sequence_number)
        );
        CREATE INDEX ix_v023_channel_activation_latest
          ON data.v023_dataset_channel_activation(dataset_key,channel_key,sequence_number DESC);

        ALTER TABLE ops.v023_data_refresh_run
          ADD CONSTRAINT fk_v023_refresh_activation
          FOREIGN KEY (activation_event_id)
          REFERENCES data.v023_dataset_channel_activation(dataset_channel_activation_id);

        CREATE TABLE factor.v023_construction_snapshot (
          construction_snapshot_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          factor_library_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          checkpoint_policy_fingerprint text NOT NULL CHECK (checkpoint_policy_fingerprint ~ '^[0-9a-f]{64}$'),
          construction_index_fingerprint text NOT NULL UNIQUE CHECK (construction_index_fingerprint ~ '^[0-9a-f]{64}$'),
          snapshot_document jsonb NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now()
        );

        CREATE TABLE factor.v023_processing_node_bundle (
          processing_node_bundle_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          construction_snapshot_id uuid NOT NULL REFERENCES factor.v023_construction_snapshot(construction_snapshot_id),
          base_factor_materialization_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          dataset_publication_id uuid NOT NULL REFERENCES data.dataset_publication(dataset_publication_id),
          bundle_fingerprint text NOT NULL UNIQUE CHECK (bundle_fingerprint ~ '^[0-9a-f]{64}$'),
          calculation_context_fingerprint text NOT NULL CHECK (calculation_context_fingerprint ~ '^[0-9a-f]{64}$'),
          node_set_fingerprint text NOT NULL CHECK (node_set_fingerprint ~ '^[0-9a-f]{64}$'),
          coverage_start date NOT NULL,
          coverage_end date NOT NULL,
          row_count bigint NOT NULL CHECK (row_count >= 0),
          status text NOT NULL CHECK (status IN ('building','published','failed','corrupt')),
          manifest_document jsonb NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (coverage_start <= coverage_end)
        );
        CREATE INDEX ix_v023_node_bundle_context
          ON factor.v023_processing_node_bundle(calculation_context_fingerprint,status);

        CREATE TABLE factor.v023_processing_node_bundle_column (
          processing_node_bundle_column_id uuid PRIMARY KEY,
          processing_node_bundle_id uuid NOT NULL REFERENCES factor.v023_processing_node_bundle(processing_node_bundle_id),
          semantic_node_fingerprint text NOT NULL CHECK (semantic_node_fingerprint ~ '^[0-9a-f]{64}$'),
          expression_fingerprint text NOT NULL CHECK (expression_fingerprint ~ '^[0-9a-f]{64}$'),
          physical_column text NOT NULL,
          operator_key text NOT NULL,
          operator_semantic_version integer NOT NULL CHECK (operator_semantic_version >= 1),
          dtype text NOT NULL,
          unit text NOT NULL,
          axis text NOT NULL,
          known_at text NOT NULL,
          role_document jsonb NOT NULL,
          UNIQUE (processing_node_bundle_id,semantic_node_fingerprint),
          UNIQUE (processing_node_bundle_id,physical_column)
        );

        CREATE TABLE factor.v023_processing_diagnostic_job (
          processing_diagnostic_job_id uuid PRIMARY KEY,
          result_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          construction_snapshot_id uuid NOT NULL REFERENCES factor.v023_construction_snapshot(construction_snapshot_id),
          definition_id text NOT NULL,
          request_mode text NOT NULL CHECK (request_mode IN ('automatic','full_path')),
          request_fingerprint text NOT NULL UNIQUE CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
          status text NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
          attempt_number integer NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
          lease_owner text,
          lease_expires_at timestamptz,
          requested_at timestamptz NOT NULL,
          started_at timestamptz,
          completed_at timestamptz,
          first_root_cause_code text,
          first_root_cause_message text,
          requested_node_fingerprints text[] NOT NULL,
          CHECK ((lease_owner IS NULL) = (lease_expires_at IS NULL))
        );
        CREATE INDEX ix_v023_processing_diag_job_status
          ON factor.v023_processing_diagnostic_job(status,requested_at);

        CREATE TABLE factor.v023_processing_diagnostic_set (
          processing_diagnostic_set_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          processing_diagnostic_job_id uuid NOT NULL UNIQUE REFERENCES factor.v023_processing_diagnostic_job(processing_diagnostic_job_id),
          result_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          construction_snapshot_id uuid NOT NULL REFERENCES factor.v023_construction_snapshot(construction_snapshot_id),
          definition_id text NOT NULL,
          diagnostic_fingerprint text NOT NULL UNIQUE CHECK (diagnostic_fingerprint ~ '^[0-9a-f]{64}$'),
          dataset_publication_id uuid NOT NULL REFERENCES data.dataset_publication(dataset_publication_id),
          calculation_context_fingerprint text NOT NULL CHECK (calculation_context_fingerprint ~ '^[0-9a-f]{64}$'),
          evaluation_context_fingerprint text NOT NULL CHECK (evaluation_context_fingerprint ~ '^[0-9a-f]{64}$'),
          frequency text NOT NULL CHECK (frequency IN ('weekly','monthly')),
          target_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          metric_engine_version text NOT NULL,
          coverage_start date NOT NULL,
          coverage_end date NOT NULL,
          availability text NOT NULL CHECK (availability IN ('available','partial')),
          periodic_payload_manifest jsonb NOT NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (coverage_start <= coverage_end)
        );

        CREATE TABLE factor.v023_processing_diagnostic_bundle (
          processing_diagnostic_set_id uuid NOT NULL REFERENCES factor.v023_processing_diagnostic_set(processing_diagnostic_set_id),
          processing_node_bundle_id uuid NOT NULL REFERENCES factor.v023_processing_node_bundle(processing_node_bundle_id),
          ordinal integer NOT NULL CHECK (ordinal >= 0),
          PRIMARY KEY (processing_diagnostic_set_id,processing_node_bundle_id),
          UNIQUE (processing_diagnostic_set_id,ordinal)
        );

        CREATE TABLE factor.v023_processing_node_diagnostic_summary (
          processing_node_diagnostic_summary_id uuid PRIMARY KEY,
          processing_diagnostic_set_id uuid NOT NULL REFERENCES factor.v023_processing_diagnostic_set(processing_diagnostic_set_id),
          semantic_node_fingerprint text NOT NULL CHECK (semantic_node_fingerprint ~ '^[0-9a-f]{64}$'),
          metric_family text NOT NULL CHECK (metric_family IN ('continuous','event','na')),
          eligible boolean NOT NULL,
          reason_code text,
          expected_count bigint NOT NULL CHECK (expected_count >= 0),
          observed_count bigint NOT NULL CHECK (observed_count >= 0),
          coverage_ratio double precision NOT NULL CHECK (coverage_ratio BETWEEN 0 AND 1),
          summary_document jsonb NOT NULL,
          UNIQUE (processing_diagnostic_set_id,semantic_node_fingerprint)
        );

        CREATE TABLE factor.v023_processing_edge_diagnostic (
          processing_edge_diagnostic_id uuid PRIMARY KEY,
          processing_diagnostic_set_id uuid NOT NULL REFERENCES factor.v023_processing_diagnostic_set(processing_diagnostic_set_id),
          parent_fingerprint text NOT NULL CHECK (parent_fingerprint ~ '^[0-9a-f]{64}$'),
          child_fingerprint text NOT NULL CHECK (child_fingerprint ~ '^[0-9a-f]{64}$'),
          ordinal integer NOT NULL CHECK (ordinal >= 0),
          diagnostic_document jsonb NOT NULL,
          UNIQUE (processing_diagnostic_set_id,parent_fingerprint,child_fingerprint,ordinal)
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE ops.v023_data_refresh_run DROP CONSTRAINT fk_v023_refresh_activation;
        ALTER TABLE ops.v023_data_refresh_run DROP CONSTRAINT fk_v023_refresh_candidate_manifest;
        DROP TABLE factor.v023_processing_edge_diagnostic;
        DROP TABLE factor.v023_processing_node_diagnostic_summary;
        DROP TABLE factor.v023_processing_diagnostic_bundle;
        DROP TABLE factor.v023_processing_diagnostic_set;
        DROP TABLE factor.v023_processing_diagnostic_job;
        DROP TABLE factor.v023_processing_node_bundle_column;
        DROP TABLE factor.v023_processing_node_bundle;
        DROP TABLE factor.v023_construction_snapshot;
        DROP TABLE data.v023_dataset_channel_activation;
        DROP TABLE data.v023_dataset_revision_partition;
        DROP TABLE data.v023_dataset_revision_manifest;
        DROP TABLE ops.v023_data_refresh_event;
        DROP TABLE ops.v023_data_refresh_attempt;
        DROP TABLE ops.v023_data_refresh_run;
        DROP TABLE data.v023_refresh_scope_snapshot;
        """
    )
