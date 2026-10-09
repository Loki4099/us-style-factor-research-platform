"""Asset-owned reviewed lifecycle heads, retaining immutable legacy evidence."""
from alembic import op
revision = "20261008_041_lifecycle_head"
down_revision = "20261008_040_distributions"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().exec_driver_sql("SELECT current_database()").scalar() != "style_rotation_v030_candidate":
        raise ValueError("lifecycle_head_requires_candidate")
    op.execute("""CREATE TABLE data.reviewed_lifecycle_head (
      event_key text PRIMARY KEY,
      lifecycle_event_id uuid NOT NULL REFERENCES catalog.security_lifecycle_event(lifecycle_event_id),
      source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
      source_fingerprint text NOT NULL CHECK(length(source_fingerprint)=64)
    )""")


def downgrade():
    raise RuntimeError("Restore verified matching code and database backup")
