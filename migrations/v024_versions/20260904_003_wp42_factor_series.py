"""WP4.2 independent Factor Series revisions and activation heads.

Revision ID: 20260904_003_wp42_factor_series
Revises: 20260904_002_wp41_reader
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260904_003_wp42_factor_series"
down_revision = "20260904_002_wp41_reader"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "factor_series",
        sa.Column("factor_series_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("usage_profile", sa.String(length=32), nullable=False),
        sa.Column("universe_definition_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("factor_definition_id", sa.String(length=160), nullable=False),
        sa.Column("factor_definition_semantic_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("series_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "factor_definition_semantic_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_definition_semantic_hash",
        ),
        sa.CheckConstraint(
            "series_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_series_hash",
        ),
        sa.CheckConstraint(
            "usage_profile IN ('research_backtest','production_current')",
            name="ck_factor_series_usage_profile",
        ),
        sa.ForeignKeyConstraint(
            ["universe_definition_id"],
            ["catalog.universe_definition.universe_definition_id"],
            name="fk_factor_series_universe",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("factor_series_id", name="pk_factor_series"),
        sa.UniqueConstraint("series_fingerprint", name="uq_factor_series_series_fingerprint"),
        sa.UniqueConstraint(
            "usage_profile",
            "universe_definition_id",
            "factor_definition_id",
            "factor_definition_semantic_fingerprint",
            name="uq_factor_series_stable_identity",
        ),
        schema="data",
    )
    op.create_table(
        "factor_series_revision",
        sa.Column("factor_series_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("factor_series_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_factor_series_revision_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("asset_pool_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("data_binding_set_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("quality_gate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("factor_dataset_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dependency_set_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("coverage_start", sa.Date(), nullable=False),
        sa.Column("coverage_end", sa.Date(), nullable=False),
        sa.Column(
            "partition_payload_hashes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("lineage_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("validation_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("revision_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("manifest_uri", sa.Text(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "coverage_end >= coverage_start",
            name="ck_factor_series_revision_coverage_order",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(partition_payload_hashes) = 'array' "
            "AND jsonb_array_length(partition_payload_hashes) > 0",
            name="ck_factor_series_revision_partition_hashes_nonempty",
        ),
        sa.CheckConstraint(
            "dependency_set_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_revision_dependency_set_hash",
        ),
        sa.CheckConstraint(
            "lineage_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_revision_lineage_hash",
        ),
        sa.CheckConstraint(
            "revision_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_revision_revision_hash",
        ),
        sa.CheckConstraint(
            "validation_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_revision_validation_hash",
        ),
        sa.ForeignKeyConstraint(
            ["asset_pool_revision_id"],
            ["data.asset_pool_release.asset_pool_revision_id"],
            name="fk_factor_rev_pool",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["factor_dataset_revision_id"],
            ["data.dataset_revision.dataset_revision_id"],
            name="fk_factor_rev_dataset",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["factor_series_id"],
            ["data.factor_series.factor_series_id"],
            name="fk_factor_rev_series",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["parent_factor_series_revision_id"],
            ["data.factor_series_revision.factor_series_revision_id"],
            name="fk_factor_rev_parent",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["quality_gate_id"],
            ["data.quality_gate_assessment.quality_gate_id"],
            name="fk_factor_rev_gate",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("factor_series_revision_id", name="pk_factor_series_revision"),
        sa.UniqueConstraint(
            "factor_dataset_revision_id",
            name="uq_factor_series_revision_factor_dataset_revision_id",
        ),
        sa.UniqueConstraint(
            "revision_fingerprint", name="uq_factor_series_revision_revision_fingerprint"
        ),
        schema="data",
    )
    op.create_index(
        "ix_factor_series_revision_compatible",
        "factor_series_revision",
        [
            "factor_series_id",
            "asset_pool_revision_id",
            "data_binding_set_id",
            "quality_gate_id",
            "dependency_set_fingerprint",
            "coverage_start",
            "coverage_end",
        ],
        schema="data",
    )
    op.create_table(
        "factor_series_revision_input",
        sa.Column("factor_series_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dependency_role", sa.String(length=96), nullable=False),
        sa.Column("revision_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "ordinal >= 0", name="ck_factor_series_revision_input_ordinal_nonnegative"
        ),
        sa.CheckConstraint(
            "revision_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_factor_series_revision_input_revision_hash",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_revision_id"],
            ["data.dataset_revision.dataset_revision_id"],
            name="fk_factor_input_dataset",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["factor_series_revision_id"],
            ["data.factor_series_revision.factor_series_revision_id"],
            name="fk_factor_input_revision",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "factor_series_revision_id",
            "dataset_revision_id",
            "dependency_role",
            name="pk_factor_series_revision_input",
        ),
        schema="data",
    )
    op.create_index(
        "ix_factor_series_revision_input_dataset",
        "factor_series_revision_input",
        ["dataset_revision_id"],
        schema="data",
    )
    op.create_table(
        "factor_series_head",
        sa.Column("usage_profile", sa.String(length=32), nullable=False),
        sa.Column("activation_channel", sa.String(length=96), nullable=False),
        sa.Column("factor_definition_id", sa.String(length=160), nullable=False),
        sa.Column("factor_series_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("generation", sa.BigInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("generation >= 1", name="ck_factor_series_head_generation_positive"),
        sa.CheckConstraint(
            "usage_profile IN ('research_backtest','production_current')",
            name="ck_factor_series_head_usage_profile",
        ),
        sa.ForeignKeyConstraint(
            ["factor_series_revision_id"],
            ["data.factor_series_revision.factor_series_revision_id"],
            name="fk_factor_head_revision",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "usage_profile",
            "activation_channel",
            "factor_definition_id",
            name="pk_factor_series_head",
        ),
        schema="data",
    )

    op.execute(
        """
        CREATE FUNCTION data.validate_factor_series_revision() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          series_record record;
          release_record record;
          dataset_record record;
        BEGIN
          SELECT usage_profile, universe_definition_id, factor_definition_id
            INTO series_record
            FROM data.factor_series
           WHERE factor_series_id = NEW.factor_series_id;
          SELECT r.usage_profile, r.universe_definition_id, r.data_binding_set_id,
                 r.quality_gate_id, q.admission_status
            INTO release_record
            FROM data.asset_pool_release r
            JOIN data.quality_gate_assessment q
              ON q.quality_gate_id = r.quality_gate_id
             AND q.asset_pool_revision_id = r.asset_pool_revision_id
           WHERE r.asset_pool_revision_id = NEW.asset_pool_revision_id;
          SELECT dataset_key, coverage_start, coverage_end
            INTO dataset_record
            FROM data.dataset_revision
           WHERE dataset_revision_id = NEW.factor_dataset_revision_id;
          IF NOT FOUND
             OR series_record.usage_profile <> release_record.usage_profile
             OR series_record.universe_definition_id <> release_record.universe_definition_id
             OR NEW.data_binding_set_id <> release_record.data_binding_set_id
             OR NEW.quality_gate_id <> release_record.quality_gate_id
             OR release_record.admission_status <> 'passed'
             OR dataset_record.dataset_key NOT IN
                ('factor_value_daily','factor_context_value_daily')
             OR dataset_record.coverage_start <> NEW.coverage_start
             OR dataset_record.coverage_end <> NEW.coverage_end THEN
            RAISE EXCEPTION 'v024_factor_revision_requires_exact_passed_inputs';
          END IF;
          IF NEW.parent_factor_series_revision_id IS NOT NULL
             AND NOT EXISTS (
               SELECT 1 FROM data.factor_series_revision parent
                WHERE parent.factor_series_revision_id = NEW.parent_factor_series_revision_id
                  AND parent.factor_series_id = NEW.factor_series_id
             ) THEN
            RAISE EXCEPTION 'v024_factor_revision_parent_differs_from_series';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_factor_series_revision_validate
        BEFORE INSERT ON data.factor_series_revision
        FOR EACH ROW EXECUTE FUNCTION data.validate_factor_series_revision()
        """
    )
    op.execute(
        """
        CREATE FUNCTION data.validate_factor_series_revision_input() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          observed_fingerprint text;
        BEGIN
          SELECT revision_fingerprint INTO observed_fingerprint
            FROM data.dataset_revision
           WHERE dataset_revision_id = NEW.dataset_revision_id;
          IF NOT FOUND OR observed_fingerprint <> NEW.revision_fingerprint THEN
            RAISE EXCEPTION 'v024_factor_input_requires_exact_dataset_revision';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_factor_series_revision_input_validate
        BEFORE INSERT ON data.factor_series_revision_input
        FOR EACH ROW EXECUTE FUNCTION data.validate_factor_series_revision_input()
        """
    )
    op.execute(
        """
        CREATE FUNCTION data.validate_factor_series_head() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
          revision_record record;
        BEGIN
          SELECT s.usage_profile, s.factor_definition_id, r.asset_pool_revision_id,
                 p.activation_channel
            INTO revision_record
            FROM data.factor_series_revision r
            JOIN data.factor_series s ON s.factor_series_id = r.factor_series_id
            JOIN data.asset_pool_release p
              ON p.asset_pool_revision_id = r.asset_pool_revision_id
           WHERE r.factor_series_revision_id = NEW.factor_series_revision_id;
          IF NOT FOUND
             OR revision_record.usage_profile <> NEW.usage_profile
             OR revision_record.factor_definition_id <> NEW.factor_definition_id
             OR revision_record.activation_channel <> NEW.activation_channel THEN
            RAISE EXCEPTION 'v024_factor_head_requires_compatible_passed_revision';
          END IF;
          IF TG_OP = 'UPDATE' AND NEW.generation <> OLD.generation + 1 THEN
            RAISE EXCEPTION 'v024_factor_head_requires_single_generation_cas';
          END IF;
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_factor_series_head_validate
        BEFORE INSERT OR UPDATE ON data.factor_series_head
        FOR EACH ROW EXECUTE FUNCTION data.validate_factor_series_head()
        """
    )
    for table_name in (
        "factor_series",
        "factor_series_revision",
        "factor_series_revision_input",
    ):
        op.execute(
            f"CREATE TRIGGER trg_{table_name}_immutable "
            f"BEFORE UPDATE OR DELETE ON data.{table_name} "
            "FOR EACH ROW EXECUTE FUNCTION ops.reject_immutable_mutation()"
        )


def downgrade() -> None:
    op.execute("DROP FUNCTION data.validate_factor_series_head() CASCADE")
    op.execute("DROP FUNCTION data.validate_factor_series_revision_input() CASCADE")
    op.execute("DROP FUNCTION data.validate_factor_series_revision() CASCADE")
    op.drop_table("factor_series_head", schema="data")
    op.drop_index(
        "ix_factor_series_revision_input_dataset",
        table_name="factor_series_revision_input",
        schema="data",
    )
    op.drop_table("factor_series_revision_input", schema="data")
    op.drop_index(
        "ix_factor_series_revision_compatible",
        table_name="factor_series_revision",
        schema="data",
    )
    op.drop_table("factor_series_revision", schema="data")
    op.drop_table("factor_series", schema="data")
