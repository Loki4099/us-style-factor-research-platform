"""Explicit lake-only retirement receipts; no consumer fallback to retired data."""
from alembic import op
revision = "20261006_034_retirement"
down_revision = "20261004_033_task_policy"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("""CREATE TABLE data.dataset_retirement (
        dataset_revision_id uuid PRIMARY KEY REFERENCES data.dataset_revision,
        archive_manifest_hash text NOT NULL CHECK(length(archive_manifest_hash)=64),
        archive_uri text NOT NULL,
        retired_at timestamptz NOT NULL DEFAULT now(),
        receipt jsonb NOT NULL
    )""")

def downgrade():
    raise RuntimeError("Retirement evidence must not be discarded")
