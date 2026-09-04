"""WP4.1 component attestations and indexed Dataset object location.

Revision ID: 20260904_002_wp41_reader
Revises: 20260903_001_v024_baseline
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260904_002_wp41_reader"
down_revision = "20260903_001_v024_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dataset_contract_attestation",
        sa.Column("dataset_key", sa.String(length=128), nullable=False),
        sa.Column("data_contract_sha256", sa.String(length=64), nullable=False),
        sa.Column("contract_dataset_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("dataset_definition_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("conformance_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("attested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "contract_dataset_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_contract_attestation_contract_dataset_hash",
        ),
        sa.CheckConstraint(
            "data_contract_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_contract_attestation_contract_hash",
        ),
        sa.CheckConstraint(
            "dataset_definition_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_contract_attestation_definition_hash",
        ),
        sa.CheckConstraint(
            "conformance_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_contract_attestation_conformance_hash",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_key"],
            ["data.dataset_definition.dataset_key"],
            name="fk_dataset_contract_attestation_dataset_key_dataset_definition",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "dataset_key",
            "data_contract_sha256",
            name="pk_dataset_contract_attestation",
        ),
        schema="data",
    )
    op.create_table(
        "dataset_object_locator",
        sa.Column("dataset_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("revision_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("storage_backend", sa.String(length=32), nullable=False),
        sa.Column("manifest_uri", sa.Text(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=64), nullable=False),
        sa.Column("object_root_uri", sa.Text(), nullable=False),
        sa.Column("locator_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "locator_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_object_locator_locator_hash",
        ),
        sa.CheckConstraint(
            "manifest_hash ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_object_locator_manifest_hash",
        ),
        sa.CheckConstraint(
            "revision_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_dataset_object_locator_revision_hash",
        ),
        sa.CheckConstraint(
            "storage_backend IN ('local_filesystem')",
            name="ck_dataset_object_locator_storage_backend",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_revision_id"],
            ["data.dataset_revision.dataset_revision_id"],
            name="fk_dataset_object_locator_dataset_revision_id_dataset_revision",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "dataset_revision_id",
            name="pk_dataset_object_locator",
        ),
        sa.UniqueConstraint(
            "revision_fingerprint",
            name="uq_dataset_object_locator_revision_fingerprint",
        ),
        schema="data",
    )
    op.create_index(
        "ix_dataset_revision_partition_window",
        "dataset_revision_partition",
        ["dataset_revision_id", "coverage_start", "coverage_end"],
        schema="data",
        if_not_exists=True,
    )
    op.create_index(
        "ix_dataset_revision_partition_subject_scope",
        "dataset_revision_partition",
        [sa.text("(subject_scope['subject_keys'])")],
        unique=False,
        schema="data",
        postgresql_using="gin",
        if_not_exists=True,
    )
    for table_name in ("dataset_contract_attestation", "dataset_object_locator"):
        op.execute(
            f"CREATE TRIGGER trg_{table_name}_immutable "
            f"BEFORE UPDATE OR DELETE ON data.{table_name} "
            "FOR EACH ROW EXECUTE FUNCTION ops.reject_immutable_mutation()"
        )


def downgrade() -> None:
    op.drop_index(
        "ix_dataset_revision_partition_subject_scope",
        table_name="dataset_revision_partition",
        schema="data",
    )
    op.drop_index(
        "ix_dataset_revision_partition_window",
        table_name="dataset_revision_partition",
        schema="data",
    )
    op.drop_table("dataset_object_locator", schema="data")
    op.drop_table("dataset_contract_attestation", schema="data")
