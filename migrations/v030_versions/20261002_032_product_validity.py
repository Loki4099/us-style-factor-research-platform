"""Keep evidence-driven manual-product invalidation separate from user suspension."""

from alembic import op

revision = "20261002_032_product_validity"
down_revision = "20261001_031_shared_product"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
CREATE TABLE product.version_invalidation (
 product_version_id uuid NOT NULL REFERENCES product.product_version,
 lifecycle_event_id uuid NOT NULL REFERENCES catalog.security_lifecycle_event,
 reason_code text NOT NULL CHECK(reason_code='manual_member_terminal_lifecycle'),
 recorded_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(product_version_id,lifecycle_event_id)
);
CREATE FUNCTION product.guard_version_invalidation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended(NEW.product_version_id::text,32001));
 IF NOT EXISTS (
  SELECT 1 FROM product.investment_scope s
  JOIN product.investment_member m USING(product_version_id)
  JOIN catalog.security_lifecycle_event e ON e.security_sid=m.security_sid
  WHERE s.product_version_id=NEW.product_version_id AND s.scope_kind='manual_members'
   AND e.lifecycle_event_id=NEW.lifecycle_event_id AND e.known_at<=now()
   AND e.event_type IN ('cash_merger','stock_merger','delisting','liquidation')
   AND e.last_trading_session<CURRENT_DATE AND e.effective_session<=CURRENT_DATE
 ) THEN RAISE EXCEPTION 'product_invalidation_requires_confirmed_manual_member_termination'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER guard_version_invalidation BEFORE INSERT ON product.version_invalidation
 FOR EACH ROW EXECUTE FUNCTION product.guard_version_invalidation();
CREATE FUNCTION product.reject_invalidated_recommendation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended(NEW.product_version_id::text,32001));
 IF EXISTS(SELECT 1 FROM product.version_invalidation
           WHERE product_version_id=NEW.product_version_id)
 THEN RAISE EXCEPTION 'product_version_invalidated_no_new_recommendation'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER reject_invalidated_recommendation BEFORE INSERT ON product.recommendation
 FOR EACH ROW EXECUTE FUNCTION product.reject_invalidated_recommendation();
CREATE TRIGGER version_invalidation_immutable BEFORE UPDATE OR DELETE
 ON product.version_invalidation FOR EACH ROW EXECUTE FUNCTION ops.reject_immutable_mutation();
""")


def downgrade():
    raise RuntimeError("Restore a verified baseline; retain product invalidation evidence")
