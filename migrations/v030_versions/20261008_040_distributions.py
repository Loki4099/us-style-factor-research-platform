"""Reviewed non-cash distributions, independent of pool membership/lifecycle exit."""
from alembic import op
revision = "20261008_040_distributions"
down_revision = "20261007_039_publication_ready"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar() != "style_rotation_v030_candidate":
        raise ValueError("distributions_require_candidate")
    op.execute("""
    CREATE TABLE data.security_distribution_revision (
      revision_id uuid PRIMARY KEY,
      event_key text NOT NULL,
      parent_security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
      child_security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
      effective_session date NOT NULL,
      known_at timestamptz NOT NULL,
      source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
      fingerprint text NOT NULL UNIQUE CHECK(length(fingerprint)=64),
      document jsonb NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE(event_key,revision_id),
      CHECK(parent_security_sid<>child_security_sid)
    );
    CREATE TABLE data.security_distribution_head (
      event_key text PRIMARY KEY,
      revision_id uuid NOT NULL,
      FOREIGN KEY(event_key,revision_id)
        REFERENCES data.security_distribution_revision(event_key,revision_id)
    );
    CREATE INDEX security_distribution_parent ON data.security_distribution_revision(parent_security_sid);
    CREATE TRIGGER security_distribution_immutable BEFORE UPDATE OR DELETE
      ON data.security_distribution_revision FOR EACH ROW
      EXECUTE FUNCTION data.protect_asset_status_evidence();
    """)


def downgrade():
    raise RuntimeError("Restore matching verified code and database backup")
