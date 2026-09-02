# ruff: noqa: E501
"""Own Product runtime descendants and retryable payload byte deletion.

Revision ID: 20260830_189_product_payload
Revises: 20260830_188_suite_ranking
"""

from alembic import op

revision = "20260830_189_product_payload"
down_revision = "20260830_188_suite_ranking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE TABLE ops.v023_product_payload_deletion_outbox (
          product_payload_deletion_outbox_id uuid PRIMARY KEY,
          product_enrollment_id uuid NOT NULL,
          payload_object_id uuid NOT NULL,
          object_content_hash varchar(64) NOT NULL,
          storage_uri text NOT NULL,
          byte_size bigint NOT NULL CHECK (byte_size >= 0),
          status varchar(16) NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','completed','failed')),
          attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
          last_error text,
          created_at timestamptz NOT NULL DEFAULT now(),
          completed_at timestamptz,
          UNIQUE (product_enrollment_id,payload_object_id),
          CHECK ((status='completed')=(completed_at IS NOT NULL))
        );
        CREATE INDEX ix_v023_product_payload_outbox_pending
          ON ops.v023_product_payload_deletion_outbox(status,created_at)
          WHERE status IN ('pending','failed');

        CREATE OR REPLACE FUNCTION lineage.product_purge_row_allowed(
          target_schema text,target_table text,target_row jsonb
        ) RETURNS boolean LANGUAGE plpgsql AS $$
        DECLARE permitted boolean := false;
        BEGIN
          IF current_setting('style_rotation.product_purge', true) IS DISTINCT FROM
               'v0.23-product-purge' OR
             to_regclass('pg_temp.product_purge_row_allowlist') IS NULL THEN
            RETURN false;
          END IF;
          IF (target_schema,target_table) NOT IN (
            ('processing','node_output_bundle'),
            ('processing','node_output_bundle_member'),
            ('processing','v023_node_execution_attempt'),
            ('data','payload_manifest'),
            ('data','payload_manifest_partition'),
            ('data','payload_partition'),
            ('data','payload_quality_summary'),
            ('data','v022_product_input_payload_binding')
          ) THEN
            RETURN false;
          END IF;
          EXECUTE
            'SELECT EXISTS (SELECT 1 FROM pg_temp.product_purge_row_allowlist '
            'WHERE schema_name=$1 AND table_name=$2 '
            'AND row_fingerprint=md5($3::text) AND row_document=$3)'
            INTO permitted USING target_schema,target_table,target_row;
          RETURN permitted;
        END;
        $$;

        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' AND
             lineage.product_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.product_purge', true) =
               'v0.23-product-purge' AND
             TG_TABLE_SCHEMA IN ('product','lineage') THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             lineage.research_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN
            RETURN OLD;
          END IF;
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.product_purge', true) =
               'v0.23-product-purge' AND
             TG_TABLE_SCHEMA IN ('product','lineage') THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;
        DROP FUNCTION lineage.product_purge_row_allowed(text,text,jsonb);
        DROP TABLE ops.v023_product_payload_deletion_outbox;
        """
    )
