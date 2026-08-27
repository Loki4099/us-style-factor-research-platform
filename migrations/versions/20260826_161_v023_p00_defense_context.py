"""Allow exact dual-reference P00 Defense execution contexts.

Revision ID: 20260826_161_v023_p00_defense
Revises: 20260826_160_v023_signal_reuse
"""

from __future__ import annotations

from alembic import op

revision = "20260826_161_v023_p00_defense"
down_revision = "20260826_160_v023_signal_reuse"
branch_labels = None
depends_on = None

_OLD_TIMING_GUARD = """          IF NEW.input_role='timing_reference' THEN
            IF timing_rule->>'rule_type' IS DISTINCT FROM
                 'moving_average_tiered_budget' OR
               dataset_row.value_kind IS DISTINCT FROM 'daily_bar' OR
               security_key_value IS DISTINCT FROM
                 timing_rule->>'reference_asset_key' THEN
              RAISE EXCEPTION 'Timing reference input does not match the Timing Policy';
            END IF;"""

_NEW_TIMING_GUARD = """          IF NEW.input_role='timing_reference' THEN
            IF dataset_row.value_kind IS DISTINCT FROM 'daily_bar' OR
               (
                 timing_rule->>'rule_type'='moving_average_tiered_budget' AND
                 security_key_value IS DISTINCT FROM
                   timing_rule->>'reference_asset_key'
               ) OR (
                 timing_rule->>'rule_type'='rsp_spy63_p00_exposure' AND
                 security_key_value IS DISTINCT FROM
                   timing_rule->>'reference_asset_key' AND
                 security_key_value IS DISTINCT FROM
                   timing_rule->>'benchmark_asset_key'
               ) OR timing_rule->>'rule_type' NOT IN (
                 'moving_average_tiered_budget','rsp_spy63_p00_exposure'
               ) THEN
              RAISE EXCEPTION 'Timing reference input does not match the Timing Policy';
            END IF;"""

_OLD_TIMING_COUNT = """             timing_input_count<>(
               CASE WHEN timing_rule_type='fixed_budget' THEN 0 ELSE 1 END
             ) OR"""

_NEW_TIMING_COUNT = """             timing_input_count<>(
               CASE timing_rule_type
                 WHEN 'fixed_budget' THEN 0
                 WHEN 'rsp_spy63_p00_exposure' THEN 2
                 ELSE 1
               END
             ) OR"""


def _replace(function_signature: str, source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef('{function_signature}'::regprocedure)
            INTO definition;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected P00 Defense validator fragment is absent';
          END IF;
          EXECUTE replace(
            definition,
            $source${source}$source$,
            $target${target}$target$
          );
        END
        $migration$;
        """
    )


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE defense.v022_timing_policy_variant
          DROP CONSTRAINT v022_timing_policy_variant_rule_check1;
        ALTER TABLE defense.v022_timing_policy_variant
          ADD CONSTRAINT v022_timing_policy_variant_rule_check1 CHECK (
            rule->>'rule_type' IN (
              'fixed_budget','moving_average_tiered_budget','rsp_spy63_p00_exposure'
            )
          );
        ALTER TABLE defense.v022_timing_policy_version
          DROP CONSTRAINT v022_timing_policy_version_rule_check1;
        ALTER TABLE defense.v022_timing_policy_version
          ADD CONSTRAINT v022_timing_policy_version_rule_check1 CHECK (
            rule->>'rule_type' IN (
              'fixed_budget','moving_average_tiered_budget','rsp_spy63_p00_exposure'
            )
          );
        ALTER TABLE defense.v022_allocation_policy_version
          DROP CONSTRAINT v022_allocation_policy_version_rebalance_policy_check;
        ALTER TABLE defense.v022_allocation_policy_version
          ADD CONSTRAINT v022_allocation_policy_version_rebalance_policy_check CHECK (
            rebalance_policy IN ('with_strategy','union_with_weekly_policy')
          );
        """
    )
    _replace(
        "defense.validate_v022_compiled_defense_execution_data_input()",
        _OLD_TIMING_GUARD,
        _NEW_TIMING_GUARD,
    )
    _replace(
        "defense.validate_v022_compiled_defense_execution_context_complete()",
        _OLD_TIMING_COUNT,
        _NEW_TIMING_COUNT,
    )


def downgrade() -> None:
    _replace(
        "defense.validate_v022_compiled_defense_execution_context_complete()",
        _NEW_TIMING_COUNT,
        _OLD_TIMING_COUNT,
    )
    _replace(
        "defense.validate_v022_compiled_defense_execution_data_input()",
        _NEW_TIMING_GUARD,
        _OLD_TIMING_GUARD,
    )
    op.execute(
        """
        ALTER TABLE defense.v022_allocation_policy_version
          DROP CONSTRAINT v022_allocation_policy_version_rebalance_policy_check;
        ALTER TABLE defense.v022_allocation_policy_version
          ADD CONSTRAINT v022_allocation_policy_version_rebalance_policy_check CHECK (
            rebalance_policy='with_strategy'
          );
        ALTER TABLE defense.v022_timing_policy_version
          DROP CONSTRAINT v022_timing_policy_version_rule_check1;
        ALTER TABLE defense.v022_timing_policy_version
          ADD CONSTRAINT v022_timing_policy_version_rule_check1 CHECK (
            rule->>'rule_type' IN ('fixed_budget','moving_average_tiered_budget')
          );
        ALTER TABLE defense.v022_timing_policy_variant
          DROP CONSTRAINT v022_timing_policy_variant_rule_check1;
        ALTER TABLE defense.v022_timing_policy_variant
          ADD CONSTRAINT v022_timing_policy_variant_rule_check1 CHECK (
            rule->>'rule_type' IN ('fixed_budget','moving_average_tiered_budget')
          );
        """
    )
