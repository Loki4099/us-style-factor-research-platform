"""Immutable asset-owned status evidence, separate from universe membership."""

from alembic import op

revision = "20260930_029_asset_status"
down_revision = "20260930_028_product_revisions"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("asset_status_requires_candidate")
    op.execute("""
CREATE TABLE data.asset_status_revision (
 status_revision_id uuid PRIMARY KEY,
 security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 content_fingerprint text NOT NULL CHECK(content_fingerprint ~ '^[0-9a-f]{64}$'),
 knowledge_cutoff timestamptz NOT NULL,
 evidence_document jsonb NOT NULL CHECK(jsonb_typeof(evidence_document)='object'),
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(security_sid,status_revision_id),
 UNIQUE(security_sid,content_fingerprint)
);
CREATE TABLE data.asset_status_interval (
 status_revision_id uuid NOT NULL REFERENCES data.asset_status_revision(status_revision_id),
 effective_from date NOT NULL,
 effective_to date NOT NULL,
 data_admitted boolean NOT NULL,
 has_usable_market_data boolean NOT NULL,
 is_tradable boolean NOT NULL,
 quarantined boolean NOT NULL,
 observed_at timestamptz,
 reason_codes jsonb NOT NULL CHECK(jsonb_typeof(reason_codes)='array'),
 PRIMARY KEY(status_revision_id,effective_from),
 CHECK(effective_from<effective_to)
);
CREATE TABLE data.asset_status_head (
 security_sid uuid PRIMARY KEY REFERENCES catalog.security(security_sid),
 status_revision_id uuid NOT NULL,
 generation bigint NOT NULL CHECK(generation>0),
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(security_sid,status_revision_id)
  REFERENCES data.asset_status_revision(security_sid,status_revision_id)
);
CREATE FUNCTION data.protect_asset_status_evidence() RETURNS trigger
 LANGUAGE plpgsql AS $$ BEGIN
 RAISE EXCEPTION 'asset status evidence is immutable; publish a new revision';
 END $$;
CREATE TRIGGER asset_status_revision_immutable BEFORE UPDATE OR DELETE
 ON data.asset_status_revision FOR EACH ROW EXECUTE FUNCTION data.protect_asset_status_evidence();
CREATE TRIGGER asset_status_interval_immutable BEFORE UPDATE OR DELETE
 ON data.asset_status_interval FOR EACH ROW EXECUTE FUNCTION data.protect_asset_status_evidence();
COMMENT ON TABLE data.asset_status_revision IS
 'Asset-owned status evidence with source provenance; not an exchange status feed.';
COMMENT ON TABLE data.asset_status_interval IS
 'Half-open asset status intervals. Current observations assert a single session.';
""")


def downgrade():
    raise RuntimeError("Preserve status evidence; restore a verified baseline")
