-- Candidate v0.25 timing storage. Generated from TIMING_METADATA.

-- Review artifact only: not registered in the active v0.24 Alembic chain.

-- Install through the unified v0.25 release migration after isolated PostgreSQL validation.

CREATE SCHEMA IF NOT EXISTS product;

CREATE TABLE product.timing_configuration (
	product_version_id VARCHAR(36) NOT NULL,
	fingerprint VARCHAR(64) NOT NULL,
	document JSON NOT NULL,
	head_fingerprint VARCHAR(64),
	PRIMARY KEY (product_version_id)
);

CREATE TABLE product.timing_daily_state (
	product_version_id VARCHAR(36) NOT NULL,
	decision_session DATE NOT NULL,
	fingerprint VARCHAR(64) NOT NULL,
	document JSON NOT NULL,
	PRIMARY KEY (product_version_id, decision_session),
	FOREIGN KEY(product_version_id) REFERENCES product.timing_configuration (product_version_id),
	UNIQUE (fingerprint)
);
