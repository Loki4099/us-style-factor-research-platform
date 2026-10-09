"""Immutable normalized official membership events, separate from admitted intervals."""

from alembic import op

revision = "20260930_021_membership_events"
down_revision = "20260929_020_pipeline_tasks"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE TABLE data.membership_change_event (
 event_id uuid PRIMARY KEY,
 universe_definition_id uuid NOT NULL REFERENCES catalog.universe_definition,
 snapshot_id uuid NOT NULL REFERENCES data.source_snapshot,
 content_hash char(64) NOT NULL REFERENCES data.raw_blob,
 parser_version text NOT NULL,
 source_url text NOT NULL,
 published_date date NOT NULL,
 effective_date date NOT NULL,
 action text NOT NULL CHECK(action IN ('addition','deletion')),
 source_symbol text NOT NULL,
 company_name text NOT NULL,
 first_observed_at timestamptz NOT NULL,
 event_fingerprint char(64) NOT NULL UNIQUE,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK(effective_date >= published_date),
 CHECK(first_observed_at::date >= published_date),
 CHECK(length(source_symbol)>0),
 CHECK(event_fingerprint ~ '^[a-f0-9]{64}$')
);
CREATE INDEX membership_change_by_universe_date
 ON data.membership_change_event(universe_definition_id,effective_date,source_symbol);
CREATE TRIGGER v030_member_events_immutable BEFORE UPDATE OR DELETE
 ON data.membership_change_event FOR EACH ROW
 EXECUTE FUNCTION data.v030_reject_immutable_change();
""")


def downgrade():
    raise RuntimeError("Preserve membership evidence; restore a verified baseline to roll back")
