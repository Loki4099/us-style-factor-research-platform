"""Small immutable prefix facts computed by maintenance, read by consumers."""
from alembic import op
revision = "20261006_035_signal_facts"
down_revision = "20261006_034_retirement"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("""CREATE TABLE data.signal_fact_projection (
        projection_key text PRIMARY KEY CHECK(length(projection_key)=64),
        input_document jsonb NOT NULL,
        facts jsonb NOT NULL,
        facts_hash text NOT NULL CHECK(length(facts_hash)=64),
        created_at timestamptz NOT NULL DEFAULT now()
    )""")

def downgrade():
    raise RuntimeError("Preserve input evidence")
