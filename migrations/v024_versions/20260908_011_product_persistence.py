"""Create the v0.24 Product persistence boundary.

Revision ID: 20260908_011_product_persistence
Revises: 20260908_010_product_contract
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from style_rotation.persistence.v024_schema import V024_METADATA

revision = "20260908_011_product_persistence"
down_revision = "20260908_010_product_contract"
branch_labels = None
depends_on = None

_TABLE_KEYS = (
    "product.product_definition",
    "product.product_version",
    "product.research_evidence",
    "product.research_evidence_partition",
    "product.deployment",
    "product.model_state",
    "product.recommendation",
    "product.recommendation_member",
    "product.recommendation_head",
    "ops.product_run",
)


def upgrade() -> None:
    connection = op.get_bind()
    op.execute(sa.schema.CreateSchema("product", if_not_exists=True))
    V024_METADATA.create_all(
        connection,
        tables=[V024_METADATA.tables[key] for key in _TABLE_KEYS],
        checkfirst=False,
    )
    _create_product_guards()


def downgrade() -> None:
    connection = op.get_bind()
    V024_METADATA.drop_all(
        connection,
        tables=[V024_METADATA.tables[key] for key in reversed(_TABLE_KEYS)],
        checkfirst=True,
    )
    op.execute(sa.schema.DropSchema("product", cascade=True, if_exists=True))


def _create_product_guards() -> None:
    op.execute(
        """
        CREATE FUNCTION product.guard_definition_identity() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.product_definition_id <> OLD.product_definition_id
             OR NEW.product_key <> OLD.product_key
             OR NEW.created_at <> OLD.created_at THEN
            RAISE EXCEPTION 'v024_product_definition_identity_is_immutable';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_definition_identity
        BEFORE UPDATE ON product.product_definition
        FOR EACH ROW EXECUTE FUNCTION product.guard_definition_identity()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.reject_immutable_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'v024_product_immutable_record_cannot_be_updated: %.%',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END $$
        """
    )
    for table_name in (
        "product_version",
        "research_evidence",
        "research_evidence_partition",
        "model_state",
        "recommendation",
        "recommendation_member",
    ):
        op.execute(
            f"CREATE TRIGGER trg_{table_name}_immutable "
            f"BEFORE UPDATE ON product.{table_name} "
            "FOR EACH ROW EXECUTE FUNCTION product.reject_immutable_update()"
        )

    op.execute(
        """
        CREATE FUNCTION product.validate_product_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          research_profile text;
          current_contract_hash text;
          definition_product_key text;
        BEGIN
          SELECT usage_profile INTO research_profile
            FROM data.asset_pool_release
           WHERE asset_pool_revision_id = NEW.research_asset_pool_revision_id;
          SELECT product_key INTO definition_product_key
            FROM product.product_definition
           WHERE product_definition_id = NEW.product_definition_id;
          SELECT contract_release_sha256 INTO current_contract_hash
            FROM ops.database_baseline
           WHERE release_key = 'MigratoryBird-v0.24'
             AND system_version = '0.24.0';
          IF research_profile <> 'research_backtest'
             OR definition_product_key IS NULL
             OR NEW.stable_product_key <> definition_product_key
             OR current_contract_hash IS NULL
             OR NEW.contract_release_sha256 <> current_contract_hash THEN
            RAISE EXCEPTION 'v024_product_version_requires_current_research_identity';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_version_validate
        BEFORE INSERT ON product.product_version
        FOR EACH ROW EXECUTE FUNCTION product.validate_product_version()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.validate_research_evidence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          version_record record;
        BEGIN
          SELECT v.product_research_evidence_fingerprint, v.decision_schedule_key,
                 v.market_execution_environment_key, v.benchmark_policy_key,
                 b.dataset_revision_id AS benchmark_dataset_revision_id
            INTO version_record
            FROM product.product_version v
            JOIN data.asset_pool_release r
              ON r.asset_pool_revision_id = v.research_asset_pool_revision_id
            JOIN data.asset_pool_data_binding b
              ON b.data_binding_set_id = r.data_binding_set_id
             AND b.dataset_role = 'benchmark_market'
           WHERE v.product_version_id = NEW.product_version_id;
          IF NOT FOUND
             OR version_record.product_research_evidence_fingerprint
                  <> NEW.evidence_fingerprint
             OR version_record.decision_schedule_key <> NEW.decision_schedule_key
             OR version_record.market_execution_environment_key
                  <> NEW.market_execution_environment_key
             OR version_record.benchmark_policy_key <> NEW.benchmark_policy_key
             OR version_record.benchmark_dataset_revision_id
                  <> NEW.benchmark_dataset_revision_id THEN
            RAISE EXCEPTION 'v024_product_evidence_differs_from_version_identity';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_research_evidence_validate
        BEFORE INSERT ON product.research_evidence
        FOR EACH ROW EXECUTE FUNCTION product.validate_research_evidence()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.require_version_evidence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF (
            SELECT count(*)
              FROM product.research_evidence e
             WHERE e.product_version_id = NEW.product_version_id
               AND e.evidence_fingerprint = NEW.product_research_evidence_fingerprint
          ) <> 1 THEN
            RAISE EXCEPTION 'v024_product_version_requires_exact_research_evidence';
          END IF;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_product_version_evidence_complete
        AFTER INSERT ON product.product_version
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION product.require_version_evidence()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.require_evidence_cost_profiles() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          evidence_id uuid;
          evidence_record record;
          partition_record record;
        BEGIN
          evidence_id := COALESCE(
            NEW.product_research_evidence_id,
            OLD.product_research_evidence_id
          );
          SELECT coverage_start, coverage_end, row_count
            INTO evidence_record
            FROM product.research_evidence
           WHERE product_research_evidence_id = evidence_id;
          IF NOT FOUND THEN
            RETURN NULL;
          END IF;
          SELECT count(*) AS profile_count,
                 count(DISTINCT cost_profile_key) AS distinct_profile_count,
                 min(coverage_start) AS minimum_start,
                 max(coverage_start) AS maximum_start,
                 min(coverage_end) AS minimum_end,
                 max(coverage_end) AS maximum_end,
                 min(row_count) AS minimum_rows,
                 max(row_count) AS maximum_rows,
                 sum(row_count) AS total_rows
            INTO partition_record
            FROM product.research_evidence_partition
           WHERE product_research_evidence_id = evidence_id;
          IF partition_record.profile_count <> 2
             OR partition_record.distinct_profile_count <> 2
             OR partition_record.minimum_start <> evidence_record.coverage_start
             OR partition_record.maximum_start <> evidence_record.coverage_start
             OR partition_record.minimum_end <> evidence_record.coverage_end
             OR partition_record.maximum_end <> evidence_record.coverage_end
             OR partition_record.minimum_rows <> partition_record.maximum_rows
             OR partition_record.total_rows <> evidence_record.row_count THEN
            RAISE EXCEPTION 'v024_product_evidence_requires_two_aligned_cost_profiles';
          END IF;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_research_evidence_cost_profiles
        AFTER INSERT ON product.research_evidence
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION product.require_evidence_cost_profiles()
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_research_evidence_partition_complete
        AFTER INSERT OR DELETE ON product.research_evidence_partition
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION product.require_evidence_cost_profiles()
        """
    )

    op.execute(
        """
        CREATE FUNCTION product.validate_deployment() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1
              FROM product.product_version
             WHERE product_version_id = NEW.deployed_product_version_id
               AND product_definition_id = NEW.product_definition_id
          ) THEN
            RAISE EXCEPTION 'v024_product_deployment_version_differs_from_definition';
          END IF;
          IF TG_OP = 'UPDATE' AND NEW.generation <> OLD.generation + 1 THEN
            RAISE EXCEPTION 'v024_product_deployment_requires_single_generation_cas';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_deployment_validate
        BEFORE INSERT OR UPDATE ON product.deployment
        FOR EACH ROW EXECUTE FUNCTION product.validate_deployment()
        """
    )

    op.execute(
        """
        CREATE FUNCTION product.validate_model_state() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          input_record record;
        BEGIN
          SELECT v.production_activation_channel, r.usage_profile, r.activation_channel
            INTO input_record
            FROM product.product_version v
            JOIN data.asset_pool_release r
             ON r.asset_pool_revision_id = NEW.asset_pool_revision_id
           WHERE v.product_version_id = NEW.product_version_id;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'v024_product_model_state_requires_bound_production_inputs';
          END IF;
          IF NOT FOUND
             OR input_record.usage_profile <> 'production_current'
             OR input_record.activation_channel <> input_record.production_activation_channel THEN
            RAISE EXCEPTION 'v024_product_model_state_requires_bound_production_inputs';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_model_state_validate
        BEFORE INSERT ON product.model_state
        FOR EACH ROW EXECUTE FUNCTION product.validate_model_state()
        """
    )

    op.execute(
        """
        CREATE FUNCTION product.validate_recommendation_header() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          input_record record;
        BEGIN
          SELECT v.production_activation_channel,
                 r.usage_profile,
                 r.activation_channel,
                 r.quality_gate_id,
                 d.lifecycle_state,
                 d.deployed_product_version_id
            INTO input_record
            FROM product.product_version v
            JOIN data.asset_pool_release r
              ON r.asset_pool_revision_id = NEW.asset_pool_revision_id
            JOIN data.asset_pool_head h
              ON h.usage_profile = r.usage_profile
             AND h.activation_channel = r.activation_channel
             AND h.asset_pool_revision_id = r.asset_pool_revision_id
            JOIN product.deployment d
              ON d.product_definition_id = v.product_definition_id
           WHERE v.product_version_id = NEW.product_version_id;
          IF NOT FOUND
             OR input_record.usage_profile <> 'production_current'
             OR input_record.activation_channel <> input_record.production_activation_channel
             OR input_record.quality_gate_id <> NEW.quality_gate_id
             OR input_record.lifecycle_state <> 'active'
             OR input_record.deployed_product_version_id <> NEW.product_version_id THEN
            RAISE EXCEPTION 'v024_product_recommendation_requires_active_bound_input';
          END IF;
          IF NEW.product_model_state_id IS NOT NULL AND NOT EXISTS (
            SELECT 1
              FROM product.model_state
             WHERE product_model_state_id = NEW.product_model_state_id
               AND product_version_id = NEW.product_version_id
               AND asset_pool_revision_id = NEW.asset_pool_revision_id
          ) THEN
            RAISE EXCEPTION 'v024_product_recommendation_model_state_differs';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_recommendation_validate
        BEFORE INSERT ON product.recommendation
        FOR EACH ROW EXECUTE FUNCTION product.validate_recommendation_header()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.require_recommendation_members() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          recommendation_id uuid;
          member_count bigint;
          total_weight double precision;
        BEGIN
          recommendation_id := COALESCE(
            NEW.product_recommendation_id,
            OLD.product_recommendation_id
          );
          IF NOT EXISTS (
            SELECT 1 FROM product.recommendation
             WHERE product_recommendation_id = recommendation_id
          ) THEN
            RETURN NULL;
          END IF;
          SELECT count(*), sum(target_weight)
            INTO member_count, total_weight
            FROM product.recommendation_member
           WHERE product_recommendation_id = recommendation_id;
          IF member_count = 0 OR abs(total_weight - 1.0) > 0.000000000001 THEN
            RAISE EXCEPTION 'v024_product_recommendation_requires_complete_allocation';
          END IF;
          RETURN NULL;
        END $$
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_product_recommendation_members
        AFTER INSERT ON product.recommendation
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION product.require_recommendation_members()
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_product_recommendation_member_complete
        AFTER INSERT OR DELETE ON product.recommendation_member
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION product.require_recommendation_members()
        """
    )
    op.execute(
        """
        CREATE FUNCTION product.validate_recommendation_head() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1
              FROM product.recommendation
             WHERE product_recommendation_id = NEW.product_recommendation_id
               AND product_version_id = NEW.product_version_id
          ) THEN
            RAISE EXCEPTION 'v024_product_recommendation_head_differs_from_version';
          END IF;
          IF TG_OP = 'UPDATE' AND NEW.generation <> OLD.generation + 1 THEN
            RAISE EXCEPTION 'v024_product_recommendation_head_requires_single_generation_cas';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_recommendation_head_validate
        BEFORE INSERT OR UPDATE ON product.recommendation_head
        FOR EACH ROW EXECUTE FUNCTION product.validate_recommendation_head()
        """
    )

    op.execute(
        """
        CREATE FUNCTION product.validate_product_run() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          run_record record;
        BEGIN
          SELECT v.production_activation_channel,
                 d.lifecycle_state,
                 d.deployed_product_version_id
            INTO run_record
            FROM product.product_version v
            JOIN product.deployment d
              ON d.product_definition_id = v.product_definition_id
           WHERE v.product_version_id = NEW.product_version_id;
          IF NOT FOUND
             OR run_record.lifecycle_state <> 'active'
             OR run_record.deployed_product_version_id <> NEW.product_version_id THEN
            RAISE EXCEPTION 'v024_product_run_requires_active_deployed_version';
          END IF;
          IF NEW.asset_pool_revision_id IS NOT NULL AND NOT EXISTS (
            SELECT 1
              FROM data.asset_pool_release r
             WHERE r.asset_pool_revision_id = NEW.asset_pool_revision_id
               AND r.usage_profile = 'production_current'
               AND r.activation_channel = run_record.production_activation_channel
          ) THEN
            RAISE EXCEPTION 'v024_product_run_asset_pool_differs_from_version';
          END IF;
          IF NEW.product_recommendation_id IS NOT NULL AND NOT EXISTS (
            SELECT 1
              FROM product.recommendation
             WHERE product_recommendation_id = NEW.product_recommendation_id
               AND product_version_id = NEW.product_version_id
               AND decision_session = NEW.decision_session
          ) THEN
            RAISE EXCEPTION 'v024_product_run_recommendation_differs';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_product_run_validate
        BEFORE INSERT OR UPDATE ON ops.product_run
        FOR EACH ROW EXECUTE FUNCTION product.validate_product_run()
        """
    )
