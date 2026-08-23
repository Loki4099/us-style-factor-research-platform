"""Append v0.23 Capital Gains action-component tables.

Revision ID: 20260823_144_v023_capital_gains
Revises: 20260823_143_v023_etf_context
"""

from __future__ import annotations

from alembic import op

revision = "20260823_144_v023_capital_gains"
down_revision = "20260823_143_v023_etf_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE data.v023_capital_gain_distribution (
          dataset_publication_id uuid NOT NULL
            REFERENCES data.dataset_publication,
          asset_id uuid NOT NULL REFERENCES catalog.asset,
          effective_date date NOT NULL,
          capital_gain_distribution numeric(24,10) NOT NULL
            CHECK (capital_gain_distribution>0),
          action_contract_version varchar(80) NOT NULL
            CHECK (action_contract_version='v0.23.etf_daily_market_actions.v1'),
          created_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (dataset_publication_id,asset_id,effective_date)
        );
        CREATE TRIGGER trg_v023_capital_gain_distribution_append_only
          BEFORE UPDATE OR DELETE ON data.v023_capital_gain_distribution
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();

        CREATE TABLE data.v023_alternate_capital_gain_distribution (
          alternate_observation_set_id uuid NOT NULL
            REFERENCES data.v022_alternate_observation_set,
          effective_date date NOT NULL,
          capital_gain_distribution numeric(24,10) NOT NULL
            CHECK (capital_gain_distribution>0),
          action_contract_version varchar(80) NOT NULL
            CHECK (action_contract_version='v0.23.etf_daily_market_actions.v1'),
          created_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (alternate_observation_set_id,effective_date)
        );
        CREATE TRIGGER trg_v023_alternate_capital_gain_distribution_append_only
          BEFORE UPDATE OR DELETE ON data.v023_alternate_capital_gain_distribution
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM data.v023_capital_gain_distribution)
             OR EXISTS (
               SELECT 1 FROM data.v023_alternate_capital_gain_distribution
             ) THEN
            RAISE EXCEPTION 'Cannot downgrade with v0.23 Capital Gains observations';
          END IF;
        END $$;
        DROP TABLE data.v023_alternate_capital_gain_distribution;
        DROP TABLE data.v023_capital_gain_distribution;
        """
    )
