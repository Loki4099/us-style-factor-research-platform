"""Observation audit and durable scoped publication boundaries."""

from alembic import op

revision = "20261007_039_publication_ready"
down_revision = "20261006_038_execution_binding"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("publication_requires_candidate")
    op.execute("""
CREATE TABLE data.asset_status_observation (
 security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 source_revision_id uuid NOT NULL,
 source_fingerprint text NOT NULL,
 status_revision_id uuid NOT NULL,
 observation_document jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(security_sid,source_revision_id),
 FOREIGN KEY(security_sid,status_revision_id)
 REFERENCES data.asset_status_revision(security_sid,status_revision_id)
);
CREATE TRIGGER asset_status_observation_immutable BEFORE UPDATE OR DELETE
 ON data.asset_status_observation FOR EACH ROW
 EXECUTE FUNCTION data.protect_asset_status_evidence();
CREATE TABLE ops.data_publication_batch (
 scope_key text PRIMARY KEY,
 channels jsonb NOT NULL,
 securities jsonb NOT NULL,
 state text NOT NULL CHECK(state IN ('publishing','ready','retry')),
 fence bigint NOT NULL CHECK(fence>0),
 owner_pid integer NOT NULL,
 started_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 reference_digest text,
 failure_code text
);
""")


def downgrade():
    raise RuntimeError("Restore matching verified code and database backup")
