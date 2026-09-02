# ruff: noqa: E501
"""Publish Position Defense identity and bind every compiled branch explicitly.

Revision ID: 20260830_187_unified_defense
Revises: 20260830_186_research_purge
"""

from alembic import op

revision = "20260830_187_unified_defense"
down_revision = "20260830_186_research_purge"
branch_labels = None
depends_on = None

_NONE_VERSION_ID = "85c0d376-7b84-521b-b22b-aef6799ab0ec"


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        f"""
        CREATE TABLE defense.v023_position_defense_policy_version (
          position_defense_version_id uuid PRIMARY KEY,
          variant_key varchar(40) NOT NULL,
          version_number integer NOT NULL CHECK (version_number > 0),
          artifact_fingerprint varchar(64) NOT NULL UNIQUE
            CHECK (artifact_fingerprint ~ '^[0-9a-f]{{64}}$'),
          policy_document jsonb NOT NULL CHECK (jsonb_typeof(policy_document)='object'),
          runtime_status varchar(16) NOT NULL
            CHECK (runtime_status IN ('executable','unavailable')),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (variant_key,version_number)
        );

        INSERT INTO defense.v023_position_defense_policy_version (
          position_defense_version_id,variant_key,version_number,
          artifact_fingerprint,policy_document,runtime_status
        ) VALUES
          ('{_NONE_VERSION_ID}','NONE',1,
           '9aa9448522783a7b00a199a60efb35ac1ed594e2ff340b5ddd3ed62bb151447f',
           '{{"rule":{{"kind":"none"}},"data_requirements":[]}}'::jsonb,'executable'),
          ('d0a76c9f-a4e8-5bb0-9935-f1067c7647b3','STOP_ATR2',1,
           'b1508db1eff36fee5e8bcc3c6490107db759bf5da367c9374d28ec336c8f9daa',
           '{{"rule":{{"kind":"entry_atr_exit","stop_atr_multiple":2,"take_atr_multiple":null,"trigger":"strict_close_breach","execution":"next_actual_open"}},"data_requirements":["canonical_adjusted_ohlc","causal_atr20_entry_snapshot","actual_open_trading_calendar"]}}'::jsonb,
           'unavailable'),
          ('bf02b070-2624-5c41-a072-be1897ab0b17','TAKE_ATR3',1,
           '669324f869e4672b81ab097a06cf1e0375ef4d02e3adfc22037b5a23542fcb46',
           '{{"rule":{{"kind":"entry_atr_exit","stop_atr_multiple":null,"take_atr_multiple":3,"trigger":"strict_close_breach","execution":"next_actual_open"}},"data_requirements":["canonical_adjusted_ohlc","causal_atr20_entry_snapshot","actual_open_trading_calendar"]}}'::jsonb,
           'unavailable'),
          ('6e37343d-904f-5051-ade8-cd72836eb814','BOTH_ATR2_ATR3',1,
           'ac211b0414434986f6b13dbe3f7e1b7517742f2d18256cec2da62255ad13d64f',
           '{{"rule":{{"kind":"entry_atr_exit","stop_atr_multiple":2,"take_atr_multiple":3,"trigger":"strict_close_breach","execution":"next_actual_open"}},"data_requirements":["canonical_adjusted_ohlc","causal_atr20_entry_snapshot","actual_open_trading_calendar"]}}'::jsonb,
           'unavailable');

        ALTER TABLE strategy.v022_compiled_strategy_branch
          ADD COLUMN position_defense_version_id uuid NOT NULL
          DEFAULT '{_NONE_VERSION_ID}'::uuid
          REFERENCES defense.v023_position_defense_policy_version;
        ALTER TABLE strategy.v022_compiled_strategy_branch
          ALTER COLUMN position_defense_version_id DROP DEFAULT;
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        ALTER TABLE strategy.v022_compiled_strategy_branch
          DROP COLUMN position_defense_version_id;
        DROP TABLE defense.v023_position_defense_policy_version;
        """
    )
