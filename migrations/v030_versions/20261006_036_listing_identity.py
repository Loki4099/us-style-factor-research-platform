"""One active data head for reviewed duplicate imported listing identities."""

from alembic import op

revision = "20261006_036_listing_identity"
down_revision = "20261006_035_signal_facts"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog.listing_identity_resolution (
        alias_listing_sid uuid PRIMARY KEY REFERENCES catalog.listing(listing_sid),
        canonical_listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
        security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
        evidence_fingerprint text NOT NULL CHECK(length(evidence_fingerprint)=64),
        evidence_document jsonb NOT NULL,
        resolved_at timestamptz NOT NULL DEFAULT now(),
        CHECK(alias_listing_sid<>canonical_listing_sid)
    )""")
    op.execute("""CREATE FUNCTION catalog.validate_listing_resolution() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN
      PERFORM pg_advisory_xact_lock(300036001);
      IF NOT EXISTS(SELECT 1 FROM catalog.listing a JOIN catalog.listing b
          ON a.security_sid=b.security_sid AND a.market_key=b.market_key
          AND a.currency=b.currency AND a.calendar_key=b.calendar_key
          AND a.valid_from=b.valid_from AND a.valid_to IS NOT DISTINCT FROM b.valid_to
          WHERE a.listing_sid=NEW.alias_listing_sid AND b.listing_sid=NEW.canonical_listing_sid
          AND a.security_sid=NEW.security_sid
          AND a.venue_mic='UNRESOLVED' AND b.venue_mic<>'UNRESOLVED') THEN
        RAISE EXCEPTION 'listing_resolution_identity_or_interval_mismatch';
      END IF;
      IF EXISTS(SELECT 1 FROM catalog.listing_identity_resolution
          WHERE alias_listing_sid=NEW.canonical_listing_sid
             OR canonical_listing_sid=NEW.alias_listing_sid) THEN
        RAISE EXCEPTION 'listing_resolution_chain_forbidden';
      END IF;
      IF EXISTS(SELECT 1 FROM data.asset_dimension_head
          WHERE listing_sid=NEW.alias_listing_sid) THEN
        RAISE EXCEPTION 'listing_resolution_requires_alias_head_retirement';
      END IF;
      RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER validate_listing_resolution BEFORE INSERT OR UPDATE
      ON catalog.listing_identity_resolution FOR EACH ROW
      EXECUTE FUNCTION catalog.validate_listing_resolution()""")
    op.execute("""CREATE FUNCTION catalog.guard_canonical_listing_head() RETURNS trigger
    LANGUAGE plpgsql AS $$ BEGIN
      IF EXISTS(SELECT 1 FROM catalog.listing_identity_resolution
                WHERE alias_listing_sid=NEW.listing_sid) THEN
        RAISE EXCEPTION 'retired_listing_cannot_own_current_head';
      END IF;
      RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER canonical_listing_head BEFORE INSERT OR UPDATE
      ON data.asset_dimension_head FOR EACH ROW
      EXECUTE FUNCTION catalog.guard_canonical_listing_head()""")


def downgrade():
    raise RuntimeError("Identity migration requires its verified data backup")
