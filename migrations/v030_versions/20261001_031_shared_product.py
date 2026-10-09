"""Candidate product writes admit the same complete input bundle as experiments."""

from alembic import op

revision = "20261001_031_shared_product"
down_revision = "20261001_030_membership_task"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("shared_product_inputs_require_candidate")
    op.execute(
        """
CREATE FUNCTION product.input_pool_matches(p_version uuid,p_pool uuid,p_unified boolean)
RETURNS boolean LANGUAGE sql STABLE AS $$
 SELECT EXISTS (
   SELECT 1 FROM product.product_version v
   JOIN data.asset_pool_release r ON r.asset_pool_revision_id=p_pool
   WHERE v.product_version_id=p_version AND (
     (r.usage_profile='production_current'
       AND r.activation_channel=v.production_activation_channel)
     OR (p_unified IS TRUE AND r.usage_profile='research_backtest'
       AND r.activation_channel=CASE v.production_activation_channel
                  WHEN 'production_us_stock_sp500_current' THEN 'research_us_stock_sp500_historical'
                  WHEN 'production_us_etf_exact20' THEN 'research_us_etf_exact20'
                  WHEN 'production_cn_etf_style9_plus_star1'
                    THEN 'research_cn_etf_style9_plus_star1'
                  WHEN 'production_cn_etf_industry6' THEN 'research_cn_etf_industry6'
                  ELSE NULL END)
   )
 );
$$;
"""
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION product.validate_model_state() RETURNS trigger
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
     OR NOT product.input_pool_matches(
         NEW.product_version_id, NEW.asset_pool_revision_id,
         EXISTS (SELECT 1 FROM ops.product_run pr
         WHERE pr.product_version_id=NEW.product_version_id
           AND pr.asset_pool_revision_id=NEW.asset_pool_revision_id
           AND pr.status='running'
           AND pr.input_document #>> '{unified,policy}'
               = 'candidate_unified_product_inputs_v1')) THEN
    RAISE EXCEPTION 'v024_product_model_state_requires_bound_production_inputs';
  END IF;
  RETURN NEW;
END $$
"""
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION product.validate_recommendation_header() RETURNS trigger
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
     OR NOT product.input_pool_matches(
         NEW.product_version_id, NEW.asset_pool_revision_id,
         EXISTS (SELECT 1 FROM ops.product_run pr
         WHERE pr.product_version_id=NEW.product_version_id
           AND pr.asset_pool_revision_id=NEW.asset_pool_revision_id
           AND pr.status='running'
           AND pr.input_document #>> '{unified,policy}'
               = 'candidate_unified_product_inputs_v1'))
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
CREATE OR REPLACE FUNCTION product.validate_product_run() RETURNS trigger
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
  IF NEW.asset_pool_revision_id IS NOT NULL AND NOT product.input_pool_matches(
     NEW.product_version_id, NEW.asset_pool_revision_id,
     NEW.input_document #>> '{unified,policy}' = 'candidate_unified_product_inputs_v1'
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


def downgrade():
    raise RuntimeError("Preserve unified product inputs and evidence; restore a verified baseline")
