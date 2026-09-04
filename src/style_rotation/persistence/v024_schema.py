"""The single PostgreSQL metadata baseline for MigratoryBird v0.24.

Large time-series panels live in immutable, content-addressed Parquet objects.
PostgreSQL stores identities, evidence, revision manifests, profile-specific
quality decisions, and activation heads. This module intentionally imports no
pre-v0.24 ORM model, so an empty v0.24 database cannot recreate a retired table.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from style_rotation.persistence.base import NAMING_CONVENTION

V024_SCHEMA_NAMES = ("lineage", "catalog", "data", "ops")
V024_METADATA = MetaData(naming_convention=NAMING_CONVENTION)

HASH_CHECK = "{column} ~ '^[0-9a-f]{{64}}$'"
USAGE_PROFILE_CHECK = "usage_profile IN ('research_backtest','production_current')"


def _uuid(name: str, *, nullable: bool = False) -> Column[Any]:
    return Column(name, UUID(as_uuid=True), nullable=nullable)


def _created_at() -> Column[Any]:
    return Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


database_baseline = Table(
    "database_baseline",
    V024_METADATA,
    _uuid("database_baseline_id"),
    Column("release_key", String(64), nullable=False),
    Column("system_version", String(32), nullable=False),
    Column("alembic_revision", String(32), nullable=False),
    Column("contract_release_sha256", String(64), nullable=False),
    Column("activated_at", DateTime(timezone=True), nullable=False),
    Column("baseline_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("database_baseline_id"),
    UniqueConstraint("release_key", "system_version"),
    CheckConstraint(HASH_CHECK.format(column="contract_release_sha256"), name="contract_hash"),
    CheckConstraint(HASH_CHECK.format(column="baseline_fingerprint"), name="fingerprint"),
    schema="ops",
)

artifact = Table(
    "artifact",
    V024_METADATA,
    _uuid("artifact_id"),
    Column("artifact_type", String(96), nullable=False),
    Column("artifact_key", String(512), nullable=False),
    Column("semantic_fingerprint", String(64), nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("storage_uri", Text, nullable=True),
    Column("metadata_document", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("published_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("artifact_id"),
    UniqueConstraint("artifact_type", "semantic_fingerprint"),
    CheckConstraint(HASH_CHECK.format(column="semantic_fingerprint"), name="semantic_hash"),
    CheckConstraint(HASH_CHECK.format(column="content_hash"), name="content_hash"),
    schema="lineage",
)

artifact_dependency = Table(
    "artifact_dependency",
    V024_METADATA,
    _uuid("artifact_dependency_id"),
    _uuid("artifact_id"),
    _uuid("depends_on_artifact_id"),
    Column("role", String(96), nullable=False),
    Column("ordinal", Integer, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("artifact_dependency_id"),
    ForeignKeyConstraint(["artifact_id"], ["lineage.artifact.artifact_id"], ondelete="CASCADE"),
    ForeignKeyConstraint(
        ["depends_on_artifact_id"], ["lineage.artifact.artifact_id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("artifact_id", "role", "ordinal"),
    CheckConstraint("artifact_id <> depends_on_artifact_id", name="not_self"),
    CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
    schema="lineage",
)

security = Table(
    "security",
    V024_METADATA,
    _uuid("security_sid"),
    Column("security_key", String(160), nullable=False),
    Column("name", Text, nullable=False),
    Column("asset_class", String(64), nullable=False),
    Column("instrument_type", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("security_sid"),
    UniqueConstraint("security_key"),
    schema="catalog",
)

listing = Table(
    "listing",
    V024_METADATA,
    _uuid("listing_sid"),
    _uuid("security_sid"),
    Column("venue_mic", String(16), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("calendar_key", String(64), nullable=False),
    Column("valid_from", Date, nullable=True),
    Column("valid_to", Date, nullable=True),
    _created_at(),
    PrimaryKeyConstraint("listing_sid"),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    CheckConstraint(
        "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from", name="valid_interval"
    ),
    schema="catalog",
)

identifier_interval = Table(
    "identifier_interval",
    V024_METADATA,
    _uuid("identifier_interval_id"),
    _uuid("security_sid"),
    _uuid("listing_sid", nullable=True),
    Column("provider_key", String(96), nullable=False),
    Column("identifier_type", String(64), nullable=False),
    Column("identifier_value", String(256), nullable=False),
    Column("valid_from", Date, nullable=True),
    Column("valid_to", Date, nullable=True),
    Column("evidence_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("identifier_interval_id"),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    ForeignKeyConstraint(["listing_sid"], ["catalog.listing.listing_sid"], ondelete="RESTRICT"),
    CheckConstraint(HASH_CHECK.format(column="evidence_fingerprint"), name="evidence_hash"),
    CheckConstraint(
        "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from", name="valid_interval"
    ),
    schema="catalog",
)
Index(
    "ix_identifier_interval_lookup",
    identifier_interval.c.provider_key,
    identifier_interval.c.identifier_type,
    identifier_interval.c.identifier_value,
)

universe_definition = Table(
    "universe_definition",
    V024_METADATA,
    _uuid("universe_definition_id"),
    Column("universe_key", String(160), nullable=False),
    Column("membership_mode", String(64), nullable=False),
    Column("methodology_document", JSONB, nullable=False),
    Column("methodology_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("universe_definition_id"),
    UniqueConstraint("universe_key", "methodology_fingerprint"),
    CheckConstraint(HASH_CHECK.format(column="methodology_fingerprint"), name="methodology_hash"),
    schema="catalog",
)

security_lifecycle_event = Table(
    "security_lifecycle_event",
    V024_METADATA,
    _uuid("lifecycle_event_id"),
    _uuid("lifecycle_revision_id"),
    _uuid("security_sid"),
    Column("event_type", String(64), nullable=False),
    Column("known_at", DateTime(timezone=True), nullable=False),
    Column("effective_session", Date, nullable=False),
    Column("last_trading_session", Date, nullable=True),
    Column("settlement_session", Date, nullable=True),
    Column("settlement_document", JSONB, nullable=True),
    Column("evidence_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("lifecycle_event_id"),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    CheckConstraint(HASH_CHECK.format(column="evidence_fingerprint"), name="evidence_hash"),
    schema="catalog",
)

source_snapshot = Table(
    "source_snapshot",
    V024_METADATA,
    _uuid("snapshot_id"),
    _uuid("artifact_id"),
    Column("content_hash", String(64), nullable=False),
    Column("series_key", String(128), nullable=False),
    Column("series_version", BigInteger, nullable=False),
    Column("subject_identity", String(64), nullable=False),
    Column("subject_key", String(256), nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False),
    Column("fetched_at", DateTime(timezone=True), nullable=False),
    Column("as_of_at", DateTime(timezone=True), nullable=False),
    Column("media_type", String(128), nullable=False),
    Column("byte_count", BigInteger, nullable=False),
    Column("object_uri", Text, nullable=False),
    Column("request_parameters", JSONB, nullable=False),
    Column("response_metadata", JSONB, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("snapshot_id"),
    ForeignKeyConstraint(["artifact_id"], ["lineage.artifact.artifact_id"], ondelete="RESTRICT"),
    UniqueConstraint("artifact_id"),
    CheckConstraint(HASH_CHECK.format(column="content_hash"), name="content_hash"),
    CheckConstraint("series_version >= 1", name="series_version_positive"),
    CheckConstraint("byte_count > 0", name="byte_count_positive"),
    CheckConstraint("fetched_at >= requested_at", name="request_order"),
    schema="data",
)

qualified_import_snapshot = Table(
    "qualified_import_snapshot",
    V024_METADATA,
    _uuid("import_snapshot_id"),
    _uuid("artifact_id"),
    Column("content_hash", String(64), nullable=False),
    Column("source_system_key", String(128), nullable=False),
    Column("source_release_key", String(256), nullable=False),
    Column("source_schema_fingerprint", String(64), nullable=False),
    Column("extraction_fingerprint", String(64), nullable=False),
    Column("extracted_at", DateTime(timezone=True), nullable=False),
    Column("knowledge_cutoff_at", DateTime(timezone=True), nullable=False),
    Column("media_type", String(128), nullable=False),
    Column("byte_count", BigInteger, nullable=False),
    Column("row_count", BigInteger, nullable=False),
    Column("object_uri", Text, nullable=False),
    Column("reconciliation_document", JSONB, nullable=False),
    Column("approval_document", JSONB, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("import_snapshot_id"),
    ForeignKeyConstraint(["artifact_id"], ["lineage.artifact.artifact_id"], ondelete="RESTRICT"),
    UniqueConstraint("artifact_id"),
    UniqueConstraint("source_system_key", "source_release_key", "content_hash"),
    CheckConstraint(HASH_CHECK.format(column="content_hash"), name="content_hash"),
    CheckConstraint(HASH_CHECK.format(column="source_schema_fingerprint"), name="schema_hash"),
    CheckConstraint(HASH_CHECK.format(column="extraction_fingerprint"), name="extraction_hash"),
    CheckConstraint("byte_count > 0", name="byte_count_positive"),
    CheckConstraint("row_count > 0", name="row_count_positive"),
    schema="data",
)

dataset_definition = Table(
    "dataset_definition",
    V024_METADATA,
    Column("dataset_key", String(128), nullable=False),
    Column("data_category", String(128), nullable=False),
    Column("subject_identity", String(64), nullable=False),
    Column("time_axis", String(64), nullable=False),
    Column("availability_axis", String(64), nullable=True),
    Column("partition_bucket_count", Integer, nullable=False),
    Column("contract_release_sha256", String(64), nullable=False),
    Column("definition_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_key"),
    CheckConstraint("partition_bucket_count > 0", name="bucket_count_positive"),
    CheckConstraint(HASH_CHECK.format(column="contract_release_sha256"), name="contract_hash"),
    CheckConstraint(HASH_CHECK.format(column="definition_fingerprint"), name="definition_hash"),
    schema="data",
)

dataset_contract_attestation = Table(
    "dataset_contract_attestation",
    V024_METADATA,
    Column("dataset_key", String(128), nullable=False),
    Column("data_contract_sha256", String(64), nullable=False),
    Column("contract_dataset_fingerprint", String(64), nullable=False),
    Column("dataset_definition_fingerprint", String(64), nullable=False),
    Column("conformance_fingerprint", String(64), nullable=False),
    Column("attested_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_key", "data_contract_sha256"),
    ForeignKeyConstraint(
        ["dataset_key"], ["data.dataset_definition.dataset_key"], ondelete="RESTRICT"
    ),
    CheckConstraint(HASH_CHECK.format(column="data_contract_sha256"), name="contract_hash"),
    CheckConstraint(
        HASH_CHECK.format(column="contract_dataset_fingerprint"), name="contract_dataset_hash"
    ),
    CheckConstraint(
        HASH_CHECK.format(column="dataset_definition_fingerprint"), name="definition_hash"
    ),
    CheckConstraint(HASH_CHECK.format(column="conformance_fingerprint"), name="conformance_hash"),
    schema="data",
)

dataset_revision = Table(
    "dataset_revision",
    V024_METADATA,
    _uuid("dataset_revision_id"),
    Column("dataset_key", String(128), nullable=False),
    _uuid("artifact_id"),
    _uuid("parent_revision_id", nullable=True),
    Column("revision_fingerprint", String(64), nullable=False),
    Column("schema_fingerprint", String(64), nullable=False),
    Column("cleaning_fingerprint", String(64), nullable=False),
    Column("generation_fingerprint", String(64), nullable=False),
    Column("knowledge_cutoff_at", DateTime(timezone=True), nullable=False),
    Column("coverage_start", Date, nullable=False),
    Column("coverage_end", Date, nullable=False),
    Column("row_count", BigInteger, nullable=False),
    Column("partition_count", Integer, nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_revision_id"),
    ForeignKeyConstraint(
        ["dataset_key"], ["data.dataset_definition.dataset_key"], ondelete="RESTRICT"
    ),
    ForeignKeyConstraint(["artifact_id"], ["lineage.artifact.artifact_id"], ondelete="RESTRICT"),
    ForeignKeyConstraint(
        ["parent_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("dataset_key", "revision_fingerprint"),
    CheckConstraint(HASH_CHECK.format(column="revision_fingerprint"), name="revision_hash"),
    CheckConstraint(HASH_CHECK.format(column="schema_fingerprint"), name="schema_hash"),
    CheckConstraint(HASH_CHECK.format(column="cleaning_fingerprint"), name="cleaning_hash"),
    CheckConstraint(HASH_CHECK.format(column="generation_fingerprint"), name="generation_hash"),
    CheckConstraint("coverage_end >= coverage_start", name="coverage_order"),
    CheckConstraint("row_count > 0", name="row_count_positive"),
    CheckConstraint("partition_count > 0", name="partition_count_positive"),
    schema="data",
)

dataset_revision_partition = Table(
    "dataset_revision_partition",
    V024_METADATA,
    _uuid("dataset_revision_id"),
    Column("partition_key", String(256), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("object_uri", Text, nullable=False),
    Column("byte_count", BigInteger, nullable=False),
    Column("row_count", BigInteger, nullable=False),
    Column("coverage_start", Date, nullable=False),
    Column("coverage_end", Date, nullable=False),
    Column("subject_scope", JSONB, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_revision_id", "partition_key"),
    ForeignKeyConstraint(
        ["dataset_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="CASCADE"
    ),
    CheckConstraint(HASH_CHECK.format(column="payload_hash"), name="payload_hash"),
    CheckConstraint("byte_count > 0", name="byte_count_positive"),
    CheckConstraint("row_count > 0", name="row_count_positive"),
    CheckConstraint("coverage_end >= coverage_start", name="coverage_order"),
    schema="data",
)
Index(
    "ix_dataset_revision_partition_window",
    dataset_revision_partition.c.dataset_revision_id,
    dataset_revision_partition.c.coverage_start,
    dataset_revision_partition.c.coverage_end,
)
Index(
    "ix_dataset_revision_partition_subject_scope",
    dataset_revision_partition.c.subject_scope["subject_keys"],
    postgresql_using="gin",
)

dataset_object_locator = Table(
    "dataset_object_locator",
    V024_METADATA,
    _uuid("dataset_revision_id"),
    Column("revision_fingerprint", String(64), nullable=False),
    Column("storage_backend", String(32), nullable=False),
    Column("manifest_uri", Text, nullable=False),
    Column("manifest_hash", String(64), nullable=False),
    Column("object_root_uri", Text, nullable=False),
    Column("locator_fingerprint", String(64), nullable=False),
    Column("registered_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_revision_id"),
    ForeignKeyConstraint(
        ["dataset_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("revision_fingerprint"),
    CheckConstraint(HASH_CHECK.format(column="revision_fingerprint"), name="revision_hash"),
    CheckConstraint(HASH_CHECK.format(column="manifest_hash"), name="manifest_hash"),
    CheckConstraint(HASH_CHECK.format(column="locator_fingerprint"), name="locator_hash"),
    CheckConstraint("storage_backend IN ('local_filesystem')", name="storage_backend"),
    schema="data",
)

dataset_revision_input = Table(
    "dataset_revision_input",
    V024_METADATA,
    _uuid("dataset_revision_id"),
    Column("input_kind", String(32), nullable=False),
    _uuid("input_id"),
    Column("input_fingerprint", String(64), nullable=False),
    Column("role", String(96), nullable=False),
    Column("ordinal", Integer, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("dataset_revision_id", "input_kind", "input_id", "role"),
    ForeignKeyConstraint(
        ["dataset_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="CASCADE"
    ),
    CheckConstraint(
        "input_kind IN ('source_snapshot','qualified_import_snapshot','dataset_revision')",
        name="input_kind",
    ),
    CheckConstraint(HASH_CHECK.format(column="input_fingerprint"), name="input_hash"),
    CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
    schema="data",
)

dataset_quality_assessment = Table(
    "dataset_quality_assessment",
    V024_METADATA,
    _uuid("quality_assessment_id"),
    _uuid("dataset_revision_id"),
    Column("usage_profile", String(32), nullable=False),
    Column("policy_key", String(160), nullable=False),
    Column("policy_fingerprint", String(64), nullable=False),
    Column("assessed_at", DateTime(timezone=True), nullable=False),
    Column("admission_status", String(16), nullable=False),
    Column("blocker_count", BigInteger, nullable=False),
    Column("finding_document", JSONB, nullable=False),
    Column("disclosure_document", JSONB, nullable=False),
    Column("assessment_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("quality_assessment_id"),
    ForeignKeyConstraint(
        ["dataset_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("dataset_revision_id", "usage_profile", "policy_fingerprint"),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint("admission_status IN ('passed','blocked')", name="admission_status"),
    CheckConstraint(
        "(admission_status = 'passed' AND blocker_count = 0) OR "
        "(admission_status = 'blocked' AND blocker_count > 0)",
        name="blocker_status",
    ),
    CheckConstraint(HASH_CHECK.format(column="policy_fingerprint"), name="policy_hash"),
    CheckConstraint(HASH_CHECK.format(column="assessment_fingerprint"), name="assessment_hash"),
    schema="data",
)

membership_revision = Table(
    "membership_revision",
    V024_METADATA,
    _uuid("membership_revision_id"),
    _uuid("universe_definition_id"),
    _uuid("artifact_id"),
    Column("knowledge_cutoff_at", DateTime(timezone=True), nullable=False),
    Column("coverage_start", Date, nullable=False),
    Column("coverage_end", Date, nullable=False),
    Column("content_fingerprint", String(64), nullable=False),
    Column("disclosure_document", JSONB, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("membership_revision_id"),
    ForeignKeyConstraint(
        ["universe_definition_id"],
        ["catalog.universe_definition.universe_definition_id"],
        name="fk_factor_series_universe",
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(["artifact_id"], ["lineage.artifact.artifact_id"], ondelete="RESTRICT"),
    UniqueConstraint("universe_definition_id", "content_fingerprint"),
    CheckConstraint("coverage_end >= coverage_start", name="coverage_order"),
    CheckConstraint(HASH_CHECK.format(column="content_fingerprint"), name="content_hash"),
    schema="data",
)

universe_membership_interval = Table(
    "universe_membership_interval",
    V024_METADATA,
    _uuid("membership_revision_id"),
    _uuid("universe_definition_id"),
    _uuid("security_sid"),
    Column("effective_from", Date, nullable=False),
    Column("effective_to", Date, nullable=True),
    Column("known_at", DateTime(timezone=True), nullable=False),
    Column("knowledge_class", String(64), nullable=False),
    Column("source_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("membership_revision_id", "security_sid", "effective_from"),
    ForeignKeyConstraint(
        ["membership_revision_id"],
        ["data.membership_revision.membership_revision_id"],
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["universe_definition_id"],
        ["catalog.universe_definition.universe_definition_id"],
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    CheckConstraint(
        "effective_to IS NULL OR effective_to > effective_from", name="effective_interval"
    ),
    CheckConstraint(HASH_CHECK.format(column="source_fingerprint"), name="source_hash"),
    schema="data",
)

asset_pool_data_binding = Table(
    "asset_pool_data_binding",
    V024_METADATA,
    _uuid("data_binding_set_id"),
    Column("dataset_role", String(96), nullable=False),
    Column("data_category", String(128), nullable=False),
    Column("dataset_key", String(128), nullable=False),
    _uuid("dataset_revision_id"),
    Column("usage_profile", String(32), nullable=False),
    Column("requirement_level", String(16), nullable=False),
    _uuid("quality_assessment_id"),
    _created_at(),
    PrimaryKeyConstraint("data_binding_set_id", "dataset_role"),
    ForeignKeyConstraint(
        ["dataset_key"], ["data.dataset_definition.dataset_key"], ondelete="RESTRICT"
    ),
    ForeignKeyConstraint(
        ["dataset_revision_id"], ["data.dataset_revision.dataset_revision_id"], ondelete="RESTRICT"
    ),
    ForeignKeyConstraint(
        ["quality_assessment_id"],
        ["data.dataset_quality_assessment.quality_assessment_id"],
        ondelete="RESTRICT",
    ),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint(
        "requirement_level IN ('required','optional','conditional')", name="requirement_level"
    ),
    schema="data",
)

asset_pool_release = Table(
    "asset_pool_release",
    V024_METADATA,
    _uuid("asset_pool_revision_id"),
    Column("usage_profile", String(32), nullable=False),
    Column("activation_channel", String(96), nullable=False),
    _uuid("universe_definition_id"),
    _uuid("membership_revision_id"),
    _uuid("data_binding_set_id"),
    _uuid("eligibility_revision_id"),
    _uuid("quality_gate_id"),
    Column("knowledge_cutoff_at", DateTime(timezone=True), nullable=False),
    Column("coverage_start", Date, nullable=False),
    Column("coverage_end", Date, nullable=False),
    Column("release_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("asset_pool_revision_id"),
    ForeignKeyConstraint(
        ["universe_definition_id"],
        ["catalog.universe_definition.universe_definition_id"],
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(
        ["membership_revision_id"],
        ["data.membership_revision.membership_revision_id"],
        ondelete="RESTRICT",
    ),
    UniqueConstraint("usage_profile", "release_fingerprint"),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint(
        "eligibility_revision_id = asset_pool_revision_id", name="eligibility_identity"
    ),
    CheckConstraint("coverage_end >= coverage_start", name="coverage_order"),
    CheckConstraint(HASH_CHECK.format(column="release_fingerprint"), name="release_hash"),
    schema="data",
)

quality_gate_assessment = Table(
    "quality_gate_assessment",
    V024_METADATA,
    _uuid("quality_gate_id"),
    _uuid("asset_pool_revision_id"),
    Column("usage_profile", String(32), nullable=False),
    Column("policy_key", String(160), nullable=False),
    Column("assessed_at", DateTime(timezone=True), nullable=False),
    Column("admission_status", String(16), nullable=False),
    Column("blocker_count", BigInteger, nullable=False),
    Column("disclosure_document", JSONB, nullable=False),
    Column("assessment_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("quality_gate_id"),
    ForeignKeyConstraint(
        ["asset_pool_revision_id"],
        ["data.asset_pool_release.asset_pool_revision_id"],
        ondelete="CASCADE",
        deferrable=True,
        initially="DEFERRED",
    ),
    UniqueConstraint("asset_pool_revision_id", "usage_profile"),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint("admission_status IN ('passed','blocked')", name="admission_status"),
    CheckConstraint(
        "(admission_status = 'passed' AND blocker_count = 0) OR "
        "(admission_status = 'blocked' AND blocker_count > 0)",
        name="blocker_status",
    ),
    CheckConstraint(HASH_CHECK.format(column="assessment_fingerprint"), name="assessment_hash"),
    schema="data",
)

# Add the reciprocal release -> gate relation as a deferred ALTER constraint to
# keep the contract's exact bidirectional binding insertable in one transaction.
asset_pool_release.append_constraint(
    ForeignKeyConstraint(
        ["quality_gate_id"],
        ["data.quality_gate_assessment.quality_gate_id"],
        ondelete="RESTRICT",
        deferrable=True,
        initially="DEFERRED",
        use_alter=True,
        name="fk_asset_pool_release_quality_gate_id_quality_gate_assessment",
    )
)

research_eligibility_interval = Table(
    "research_eligibility_interval",
    V024_METADATA,
    _uuid("asset_pool_revision_id"),
    _uuid("quality_gate_id"),
    _uuid("security_sid"),
    _uuid("listing_sid"),
    Column("effective_from", Date, nullable=False),
    Column("effective_to", Date, nullable=True),
    Column("is_member", Boolean, nullable=False),
    Column("is_warmup_ready", Boolean, nullable=False),
    Column("is_selectable", Boolean, nullable=False),
    Column("is_tradable", Boolean, nullable=False),
    Column("valuation_state", String(64), nullable=False),
    Column("reason_codes", JSONB, nullable=False),
    _uuid("source_data_binding_set_id"),
    _created_at(),
    PrimaryKeyConstraint("asset_pool_revision_id", "security_sid", "effective_from"),
    ForeignKeyConstraint(
        ["asset_pool_revision_id"],
        ["data.asset_pool_release.asset_pool_revision_id"],
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["quality_gate_id"], ["data.quality_gate_assessment.quality_gate_id"], ondelete="RESTRICT"
    ),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    ForeignKeyConstraint(["listing_sid"], ["catalog.listing.listing_sid"], ondelete="RESTRICT"),
    CheckConstraint(
        "effective_to IS NULL OR effective_to > effective_from", name="effective_interval"
    ),
    CheckConstraint(
        "NOT is_selectable OR (is_member AND is_warmup_ready AND is_tradable)",
        name="selectable_prerequisites",
    ),
    schema="data",
)

production_eligibility_snapshot = Table(
    "production_eligibility_snapshot",
    V024_METADATA,
    _uuid("asset_pool_revision_id"),
    _uuid("quality_gate_id"),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    _uuid("security_sid"),
    _uuid("listing_sid"),
    Column("is_current_member", Boolean, nullable=False),
    Column("is_quotable", Boolean, nullable=False),
    Column("is_tradable", Boolean, nullable=False),
    Column("freshness_state", String(32), nullable=False),
    Column("reason_codes", JSONB, nullable=False),
    _uuid("source_data_binding_set_id"),
    _created_at(),
    PrimaryKeyConstraint("asset_pool_revision_id", "security_sid"),
    ForeignKeyConstraint(
        ["asset_pool_revision_id"],
        ["data.asset_pool_release.asset_pool_revision_id"],
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["quality_gate_id"], ["data.quality_gate_assessment.quality_gate_id"], ondelete="RESTRICT"
    ),
    ForeignKeyConstraint(["security_sid"], ["catalog.security.security_sid"], ondelete="RESTRICT"),
    ForeignKeyConstraint(["listing_sid"], ["catalog.listing.listing_sid"], ondelete="RESTRICT"),
    CheckConstraint(
        "freshness_state IN ('fresh','stale_within_policy','blocked')", name="freshness_state"
    ),
    CheckConstraint("NOT is_quotable OR freshness_state <> 'blocked'", name="quotable_freshness"),
    schema="data",
)

asset_pool_head = Table(
    "asset_pool_head",
    V024_METADATA,
    Column("usage_profile", String(32), nullable=False),
    Column("activation_channel", String(96), nullable=False),
    _uuid("asset_pool_revision_id"),
    Column("generation", BigInteger, nullable=False, server_default=text("1")),
    Column("activated_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("usage_profile", "activation_channel"),
    ForeignKeyConstraint(
        ["asset_pool_revision_id"],
        ["data.asset_pool_release.asset_pool_revision_id"],
        ondelete="RESTRICT",
    ),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint("generation >= 1", name="generation_positive"),
    schema="data",
)

factor_series = Table(
    "factor_series",
    V024_METADATA,
    _uuid("factor_series_id"),
    Column("usage_profile", String(32), nullable=False),
    _uuid("universe_definition_id"),
    Column("factor_definition_id", String(160), nullable=False),
    Column("factor_definition_semantic_fingerprint", String(64), nullable=False),
    Column("series_fingerprint", String(64), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("factor_series_id"),
    ForeignKeyConstraint(
        ["universe_definition_id"],
        ["catalog.universe_definition.universe_definition_id"],
        ondelete="RESTRICT",
    ),
    UniqueConstraint(
        "usage_profile",
        "universe_definition_id",
        "factor_definition_id",
        "factor_definition_semantic_fingerprint",
        name="uq_factor_series_stable_identity",
    ),
    UniqueConstraint("series_fingerprint"),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint(
        HASH_CHECK.format(column="factor_definition_semantic_fingerprint"),
        name="definition_semantic_hash",
    ),
    CheckConstraint(HASH_CHECK.format(column="series_fingerprint"), name="series_hash"),
    schema="data",
)

factor_series_revision = Table(
    "factor_series_revision",
    V024_METADATA,
    _uuid("factor_series_revision_id"),
    _uuid("factor_series_id"),
    _uuid("parent_factor_series_revision_id", nullable=True),
    _uuid("asset_pool_revision_id"),
    _uuid("data_binding_set_id"),
    _uuid("quality_gate_id"),
    _uuid("factor_dataset_revision_id"),
    Column("dependency_set_fingerprint", String(64), nullable=False),
    Column("coverage_start", Date, nullable=False),
    Column("coverage_end", Date, nullable=False),
    Column("partition_payload_hashes", JSONB, nullable=False),
    Column("lineage_fingerprint", String(64), nullable=False),
    Column("validation_fingerprint", String(64), nullable=False),
    Column("revision_fingerprint", String(64), nullable=False),
    Column("manifest_uri", Text, nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("factor_series_revision_id"),
    ForeignKeyConstraint(
        ["factor_series_id"],
        ["data.factor_series.factor_series_id"],
        name="fk_factor_rev_series",
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(
        ["parent_factor_series_revision_id"],
        ["data.factor_series_revision.factor_series_revision_id"],
        name="fk_factor_rev_parent",
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(
        ["asset_pool_revision_id"],
        ["data.asset_pool_release.asset_pool_revision_id"],
        name="fk_factor_rev_pool",
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(
        ["quality_gate_id"],
        ["data.quality_gate_assessment.quality_gate_id"],
        name="fk_factor_rev_gate",
        ondelete="RESTRICT",
    ),
    ForeignKeyConstraint(
        ["factor_dataset_revision_id"],
        ["data.dataset_revision.dataset_revision_id"],
        name="fk_factor_rev_dataset",
        ondelete="RESTRICT",
    ),
    UniqueConstraint("revision_fingerprint"),
    UniqueConstraint("factor_dataset_revision_id"),
    CheckConstraint("coverage_end >= coverage_start", name="coverage_order"),
    CheckConstraint(
        "jsonb_typeof(partition_payload_hashes) = 'array' "
        "AND jsonb_array_length(partition_payload_hashes) > 0",
        name="partition_hashes_nonempty",
    ),
    CheckConstraint(
        HASH_CHECK.format(column="dependency_set_fingerprint"), name="dependency_set_hash"
    ),
    CheckConstraint(HASH_CHECK.format(column="lineage_fingerprint"), name="lineage_hash"),
    CheckConstraint(HASH_CHECK.format(column="validation_fingerprint"), name="validation_hash"),
    CheckConstraint(HASH_CHECK.format(column="revision_fingerprint"), name="revision_hash"),
    schema="data",
)
Index(
    "ix_factor_series_revision_compatible",
    factor_series_revision.c.factor_series_id,
    factor_series_revision.c.asset_pool_revision_id,
    factor_series_revision.c.data_binding_set_id,
    factor_series_revision.c.quality_gate_id,
    factor_series_revision.c.dependency_set_fingerprint,
    factor_series_revision.c.coverage_start,
    factor_series_revision.c.coverage_end,
)

factor_series_revision_input = Table(
    "factor_series_revision_input",
    V024_METADATA,
    _uuid("factor_series_revision_id"),
    _uuid("dataset_revision_id"),
    Column("dependency_role", String(96), nullable=False),
    Column("revision_fingerprint", String(64), nullable=False),
    Column("ordinal", Integer, nullable=False),
    _created_at(),
    PrimaryKeyConstraint("factor_series_revision_id", "dataset_revision_id", "dependency_role"),
    ForeignKeyConstraint(
        ["factor_series_revision_id"],
        ["data.factor_series_revision.factor_series_revision_id"],
        name="fk_factor_input_revision",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["dataset_revision_id"],
        ["data.dataset_revision.dataset_revision_id"],
        name="fk_factor_input_dataset",
        ondelete="RESTRICT",
    ),
    CheckConstraint(HASH_CHECK.format(column="revision_fingerprint"), name="revision_hash"),
    CheckConstraint("ordinal >= 0", name="ordinal_nonnegative"),
    schema="data",
)
Index(
    "ix_factor_series_revision_input_dataset",
    factor_series_revision_input.c.dataset_revision_id,
)

factor_series_head = Table(
    "factor_series_head",
    V024_METADATA,
    Column("usage_profile", String(32), nullable=False),
    Column("activation_channel", String(96), nullable=False),
    Column("factor_definition_id", String(160), nullable=False),
    _uuid("factor_series_revision_id"),
    Column("generation", BigInteger, nullable=False, server_default=text("1")),
    Column("activated_at", DateTime(timezone=True), nullable=False),
    _created_at(),
    PrimaryKeyConstraint("usage_profile", "activation_channel", "factor_definition_id"),
    ForeignKeyConstraint(
        ["factor_series_revision_id"],
        ["data.factor_series_revision.factor_series_revision_id"],
        name="fk_factor_head_revision",
        ondelete="RESTRICT",
    ),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint("generation >= 1", name="generation_positive"),
    schema="data",
)

data_refresh_run = Table(
    "data_refresh_run",
    V024_METADATA,
    _uuid("data_refresh_run_id"),
    Column("usage_profile", String(32), nullable=False),
    Column("status", String(24), nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("knowledge_cutoff_at", DateTime(timezone=True), nullable=False),
    Column("plan_fingerprint", String(64), nullable=False),
    Column("lease_owner", String(160), nullable=True),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("fencing_token", BigInteger, nullable=False, server_default=text("0")),
    Column("summary_document", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    _created_at(),
    PrimaryKeyConstraint("data_refresh_run_id"),
    CheckConstraint(USAGE_PROFILE_CHECK, name="usage_profile"),
    CheckConstraint(
        "status IN ('planned','running','completed','failed','cancelled')", name="status"
    ),
    CheckConstraint(HASH_CHECK.format(column="plan_fingerprint"), name="plan_hash"),
    CheckConstraint("fencing_token >= 0", name="fencing_nonnegative"),
    schema="ops",
)

data_refresh_subject_attempt = Table(
    "data_refresh_subject_attempt",
    V024_METADATA,
    _uuid("data_refresh_subject_attempt_id"),
    _uuid("data_refresh_run_id"),
    Column("subject_identity", String(64), nullable=False),
    Column("subject_key", String(256), nullable=False),
    Column("provider_key", String(96), nullable=False),
    Column("attempt_number", Integer, nullable=False),
    Column("status", String(24), nullable=False),
    _uuid("source_snapshot_id", nullable=True),
    Column("failure_code", String(128), nullable=True),
    Column("failure_document", JSONB, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    _created_at(),
    PrimaryKeyConstraint("data_refresh_subject_attempt_id"),
    ForeignKeyConstraint(
        ["data_refresh_run_id"], ["ops.data_refresh_run.data_refresh_run_id"], ondelete="CASCADE"
    ),
    ForeignKeyConstraint(
        ["source_snapshot_id"], ["data.source_snapshot.snapshot_id"], ondelete="RESTRICT"
    ),
    UniqueConstraint("data_refresh_run_id", "subject_identity", "subject_key", "attempt_number"),
    CheckConstraint("attempt_number >= 1", name="attempt_positive"),
    CheckConstraint("status IN ('running','completed','failed','skipped')", name="status"),
    schema="ops",
)


def v024_table_names() -> tuple[str, ...]:
    """Return the exact fully-qualified v0.24 baseline inventory."""

    return tuple(sorted(f"{table.schema}.{table.name}" for table in V024_METADATA.tables.values()))
