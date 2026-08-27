"""Add the independent v0.23 current raw-price plane.

Revision ID: 20260826_164_v023_pricing
Revises: 20260826_163_v023_refresh_raw
"""

from __future__ import annotations

from alembic import op

revision = "20260826_164_v023_pricing"
down_revision = "20260826_163_v023_refresh_raw"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE product.v023_current_pricing_snapshot (
          current_pricing_snapshot_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact(artifact_id),
          data_refresh_run_id uuid NOT NULL
            REFERENCES ops.v023_data_refresh_run(data_refresh_run_id),
          dataset_key text NOT NULL,
          pricing_session date NOT NULL,
          fetched_at timestamptz NOT NULL,
          provider_key text NOT NULL,
          freshness_status text NOT NULL
            CHECK (freshness_status IN ('fresh','stale','failed')),
          freshness_reason text NOT NULL,
          snapshot_fingerprint text NOT NULL UNIQUE
            CHECK (snapshot_fingerprint ~ '^[0-9a-f]{64}$'),
          observation_count integer NOT NULL CHECK (observation_count > 0),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (dataset_key,pricing_session,snapshot_fingerprint)
        );
        CREATE INDEX ix_v023_current_pricing_latest
          ON product.v023_current_pricing_snapshot(
            dataset_key,pricing_session DESC,fetched_at DESC
          );

        CREATE TABLE product.v023_current_pricing_observation (
          current_pricing_snapshot_id uuid NOT NULL
            REFERENCES product.v023_current_pricing_snapshot(current_pricing_snapshot_id),
          security_id uuid NOT NULL REFERENCES catalog.security(security_id),
          provider_symbol text NOT NULL,
          raw_close double precision NOT NULL CHECK (raw_close > 0),
          pricing_session date NOT NULL,
          raw_snapshot_artifact_id uuid NOT NULL REFERENCES lineage.artifact(artifact_id),
          PRIMARY KEY (current_pricing_snapshot_id,security_id)
        );
        CREATE INDEX ix_v023_current_pricing_security
          ON product.v023_current_pricing_observation(security_id,pricing_session DESC);

        CREATE TRIGGER trg_v023_current_pricing_snapshot_append_only
          BEFORE UPDATE OR DELETE ON product.v023_current_pricing_snapshot
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        CREATE TRIGGER trg_v023_current_pricing_observation_append_only
          BEFORE UPDATE OR DELETE ON product.v023_current_pricing_observation
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE product.v023_current_pricing_observation")
    op.execute("DROP TABLE product.v023_current_pricing_snapshot")
