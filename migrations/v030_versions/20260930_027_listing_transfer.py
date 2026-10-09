"""Evidence-dated exchange transitions, separate from security delisting."""

from alembic import op

revision = "20260930_027_listing_transfer"
down_revision = "20260930_026_asset_history"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("listing_transfer_requires_candidate")
    op.execute("""
CREATE TABLE catalog.listing_transition (
 security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 from_listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 to_listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 effective_from date NOT NULL,
 known_at timestamptz NOT NULL,
 source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
 evidence_document jsonb NOT NULL,
 PRIMARY KEY(security_sid,effective_from),
 CHECK(from_listing_sid<>to_listing_sid)
);
COMMENT ON TABLE catalog.listing_transition IS
 'Reviewed continuity across exchange transfers; not a security delisting or pool exit.';
""")


def downgrade():
    raise RuntimeError("Retain listing transition evidence")
