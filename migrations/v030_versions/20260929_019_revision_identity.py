"""A later source observation may legitimately restore an earlier value."""

from alembic import op

revision = "20260929_019_revision_identity"
down_revision = "20260929_018_unified_lake"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""DO $$ DECLARE item record; BEGIN
        FOR item IN SELECT c.conname,n.nspname,t.relname FROM pg_constraint c
          JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace
          WHERE n.nspname='data' AND t.relname IN
('market_observation_revision','corporate_action_revision')
          AND c.contype='u' AND pg_get_constraintdef(c.oid) LIKE '%content_fingerprint%'
        LOOP EXECUTE format('ALTER TABLE %I.%I DROP CONSTRAINT
%I',item.nspname,item.relname,item.conname); END LOOP;
        END $$""")
    op.execute("""
ALTER TABLE data.market_observation_revision ADD CONSTRAINT market_observation_evidence_unique
UNIQUE(listing_sid,session_date,interval_key,source_key,price_basis,parser_version,
source_snapshot_id,content_fingerprint)""")
    op.execute("""
ALTER TABLE data.corporate_action_revision ADD CONSTRAINT corporate_action_evidence_unique
UNIQUE(listing_sid,source_key,source_event_key,parser_version,
source_snapshot_id,content_fingerprint)""")


def downgrade() -> None:
    raise RuntimeError("Preserve correction history; use the retained v0.26 database for rollback")
