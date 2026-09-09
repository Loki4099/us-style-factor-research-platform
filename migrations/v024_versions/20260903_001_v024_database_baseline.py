"""MigratoryBird v0.24 single database baseline.

Revision ID: 20260903_001_v024_baseline
Revises: None
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.persistence.v024_schema import V024_METADATA

revision = "20260903_001_v024_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Updated together with v0.24/contract_release.v0.24.0.json.  The migration
# refuses to create a baseline whose row cannot name the exact frozen release.
CONTRACT_RELEASE_SHA256 = "f991b61b6dd0d07a12cb2b532c92d16bea200f3addf4b25c40e33133ea3efb12"

_BASELINE_SCHEMA_NAMES = ("lineage", "catalog", "data", "ops")

_POST_BASELINE_TABLES = {
    "catalog.asset_information",
    "data.dataset_contract_attestation",
    "data.dataset_object_locator",
    "data.factor_series",
    "data.factor_series_revision",
    "data.factor_series_revision_input",
    "data.factor_series_head",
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
}

_IMMUTABLE_TABLES = (
    "ops.database_baseline",
    "lineage.artifact",
    "lineage.artifact_dependency",
    "catalog.security",
    "catalog.listing",
    "catalog.identifier_interval",
    "catalog.universe_definition",
    "catalog.security_lifecycle_event",
    "data.source_snapshot",
    "data.qualified_import_snapshot",
    "data.dataset_definition",
    "data.dataset_revision",
    "data.dataset_revision_partition",
    "data.dataset_revision_input",
    "data.dataset_quality_assessment",
    "data.membership_revision",
    "data.universe_membership_interval",
    "data.asset_pool_data_binding",
    "data.asset_pool_release",
    "data.quality_gate_assessment",
    "data.research_asset_state_interval",
    "data.production_eligibility_snapshot",
)


def upgrade() -> None:
    connection = op.get_bind()
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    for schema_name in _BASELINE_SCHEMA_NAMES:
        op.execute(sa.schema.CreateSchema(schema_name, if_not_exists=True))
    V024_METADATA.create_all(
        connection,
        tables=[
            table for key, table in V024_METADATA.tables.items() if key not in _POST_BASELINE_TABLES
        ],
        checkfirst=False,
    )

    _create_temporal_constraints()
    _create_activation_guards()
    _create_immutability_guards()
    _seed_baseline_identity()


def downgrade() -> None:
    connection = op.get_bind()
    V024_METADATA.drop_all(connection, checkfirst=True)
    for schema_name in reversed(_BASELINE_SCHEMA_NAMES):
        op.execute(sa.schema.DropSchema(schema_name, cascade=True, if_exists=True))


def _create_temporal_constraints() -> None:
    op.execute(
        """
        ALTER TABLE catalog.identifier_interval
        ADD CONSTRAINT ex_identifier_interval_no_overlap
        EXCLUDE USING gist (
          provider_key WITH =,
          identifier_type WITH =,
          identifier_value WITH =,
          daterange(COALESCE(valid_from, '-infinity'::date),
                    COALESCE(valid_to, 'infinity'::date), '[)') WITH &&
        )
        """
    )
    op.execute(
        """
        ALTER TABLE data.universe_membership_interval
        ADD CONSTRAINT ex_universe_membership_interval_no_overlap
        EXCLUDE USING gist (
          membership_revision_id WITH =,
          security_sid WITH =,
          daterange(effective_from, COALESCE(effective_to, 'infinity'::date), '[)') WITH &&
        )
        """
    )
    op.execute(
        """
        ALTER TABLE data.research_asset_state_interval
        ADD CONSTRAINT ex_research_asset_state_interval_no_overlap
        EXCLUDE USING gist (
          asset_pool_revision_id WITH =,
          security_sid WITH =,
          daterange(effective_from, COALESCE(effective_to, 'infinity'::date), '[)') WITH &&
        )
        """
    )


def _create_activation_guards() -> None:
    op.execute(
        """
        CREATE FUNCTION data.validate_asset_pool_binding() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          assessment_record record;
        BEGIN
          SELECT q.dataset_revision_id, q.usage_profile, q.admission_status, r.dataset_key
            INTO assessment_record
            FROM data.dataset_quality_assessment q
            JOIN data.dataset_revision r
              ON r.dataset_revision_id = q.dataset_revision_id
           WHERE q.quality_assessment_id = NEW.quality_assessment_id;
          IF NOT FOUND
             OR assessment_record.dataset_revision_id <> NEW.dataset_revision_id
             OR assessment_record.dataset_key <> NEW.dataset_key
             OR assessment_record.usage_profile <> NEW.usage_profile
             OR assessment_record.admission_status <> 'passed' THEN
            RAISE EXCEPTION 'v024_asset_binding_requires_exact_profile_passed_dataset';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_asset_pool_binding_validate
        BEFORE INSERT ON data.asset_pool_data_binding
        FOR EACH ROW EXECUTE FUNCTION data.validate_asset_pool_binding()
        """
    )
    op.execute(
        """
        CREATE FUNCTION data.validate_asset_pool_head() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          release_record record;
        BEGIN
          SELECT r.usage_profile, r.activation_channel, q.admission_status
            INTO release_record
            FROM data.asset_pool_release r
            JOIN data.quality_gate_assessment q
              ON q.quality_gate_id = r.quality_gate_id
             AND q.asset_pool_revision_id = r.asset_pool_revision_id
           WHERE r.asset_pool_revision_id = NEW.asset_pool_revision_id;
          IF NOT FOUND
             OR release_record.usage_profile <> NEW.usage_profile
             OR release_record.activation_channel <> NEW.activation_channel
             OR release_record.admission_status <> 'passed' THEN
            RAISE EXCEPTION 'v024_asset_head_requires_exact_profile_passed_release';
          END IF;
          IF TG_OP = 'UPDATE' AND NEW.generation <> OLD.generation + 1 THEN
            RAISE EXCEPTION 'v024_asset_head_requires_single_generation_cas';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_asset_pool_head_validate
        BEFORE INSERT OR UPDATE ON data.asset_pool_head
        FOR EACH ROW EXECUTE FUNCTION data.validate_asset_pool_head()
        """
    )


def _create_immutability_guards() -> None:
    op.execute(
        """
        CREATE FUNCTION ops.reject_immutable_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'v024_immutable_record_cannot_be_mutated: %.%',
            TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END $$
        """
    )
    for qualified_name in _IMMUTABLE_TABLES:
        schema_name, table_name = qualified_name.split(".", 1)
        op.execute(
            f"CREATE TRIGGER trg_{table_name}_immutable "
            f"BEFORE UPDATE OR DELETE ON {schema_name}.{table_name} "
            "FOR EACH ROW EXECUTE FUNCTION ops.reject_immutable_mutation()"
        )


def _seed_baseline_identity() -> None:
    if len(CONTRACT_RELEASE_SHA256) != 64:
        raise RuntimeError("v0.24 contract release hash was not bound into the baseline migration")
    activated_at = datetime.now(UTC)
    document = {
        "release_key": "MigratoryBird-v0.24",
        "system_version": "0.24.0",
        "alembic_revision": revision,
        "contract_release_sha256": CONTRACT_RELEASE_SHA256,
    }
    op.bulk_insert(
        V024_METADATA.tables["ops.database_baseline"],
        [
            {
                "database_baseline_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:database-baseline:{CONTRACT_RELEASE_SHA256}",
                ),
                **document,
                "activated_at": activated_at,
                "baseline_fingerprint": sha256_hexdigest(document),
            }
        ],
    )
