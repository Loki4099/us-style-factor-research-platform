-- v0.25 product schedule: daily also represents review of a mixed-frequency union.
-- The exact independent frequencies are immutable in resolved_configuration.
ALTER TABLE product.product_version DROP CONSTRAINT IF EXISTS ck_product_version_schedule;
ALTER TABLE product.product_version ADD CONSTRAINT ck_product_version_schedule CHECK (decision_schedule_key IN ('daily','weekly','monthly'));
ALTER TABLE product.research_evidence DROP CONSTRAINT IF EXISTS ck_research_evidence_schedule;
ALTER TABLE product.research_evidence ADD CONSTRAINT ck_research_evidence_schedule CHECK (decision_schedule_key IN ('daily','weekly','monthly'));
