-- Candidate instance migration: preserve research/source identities and admit
-- new Product versions only under the candidate database baseline.
CREATE OR REPLACE FUNCTION product.validate_product_version() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  research_profile text;
  current_contract_hash text;
  definition_product_key text;
BEGIN
  SELECT usage_profile INTO research_profile FROM data.asset_pool_release
   WHERE asset_pool_revision_id = NEW.research_asset_pool_revision_id;
  SELECT product_key INTO definition_product_key FROM product.product_definition
   WHERE product_definition_id = NEW.product_definition_id;
  SELECT contract_release_sha256 INTO current_contract_hash FROM ops.database_baseline
   WHERE release_key = 'MigratoryBird-v0.26' AND system_version = '0.26.0';
  IF research_profile IS DISTINCT FROM 'research_backtest'
     OR definition_product_key IS NULL
     OR NEW.stable_product_key IS DISTINCT FROM definition_product_key
     OR current_contract_hash IS NULL
     OR NEW.contract_release_sha256 IS DISTINCT FROM current_contract_hash THEN
    RAISE EXCEPTION 'product_version_requires_current_research_identity';
  END IF;
  RETURN NEW;
END $$;

