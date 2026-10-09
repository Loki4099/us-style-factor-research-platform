"""Dated evidence-backed aliases for duplicate imported security identities."""

from alembic import op

revision = "20260930_024_identity_links"
down_revision = "20260930_023_asset_dimensions"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("identity_link_migration_requires_candidate")
    op.execute("""
CREATE TABLE catalog.security_identity_resolution (
 alias_security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 canonical_security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 effective_from date NOT NULL,
 effective_to date,
 known_at timestamptz NOT NULL,
 source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
 evidence_document jsonb NOT NULL,
 PRIMARY KEY(alias_security_sid,effective_from),
 CHECK(alias_security_sid<>canonical_security_sid),
 CHECK(effective_to IS NULL OR effective_to>effective_from)
);
""")


def downgrade():
    raise RuntimeError("Identity evidence is append-only; restore a verified baseline")
