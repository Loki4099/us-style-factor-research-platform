"""Product-owned investment membership, without persistent experiment tables."""

from alembic import op

revision = "20260930_025_product_scope"
down_revision = "20260930_024_identity_links"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("product_scope_requires_candidate")
    op.execute("""
CREATE TABLE product.investment_scope (
 product_version_id uuid PRIMARY KEY REFERENCES product.product_version(product_version_id),
 scope_kind text NOT NULL CHECK(scope_kind IN ('historical_pool','manual_members')),
 universe_definition_id uuid REFERENCES catalog.universe_definition(universe_definition_id),
 selection_fingerprint char(64) NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK ((scope_kind='historical_pool') = (universe_definition_id IS NOT NULL)),
 UNIQUE(product_version_id,scope_kind)
);
CREATE TABLE product.investment_member (
 product_version_id uuid NOT NULL,
 scope_kind text NOT NULL DEFAULT 'manual_members' CHECK(scope_kind='manual_members'),
 security_sid uuid NOT NULL REFERENCES catalog.security(security_sid),
 PRIMARY KEY(product_version_id,security_sid),
 FOREIGN KEY(product_version_id,scope_kind)
 REFERENCES product.investment_scope(product_version_id,scope_kind)
);
COMMENT ON TABLE product.investment_scope IS
'Permanent product-owned investment selection. Experiments keep the same sel'
'ection contract in memory. Not a copy of market data.';
COMMENT ON TABLE product.investment_member IS
'Stable identities explicitly selected by the user and retained on product p'
'romotion. Do not remove members for missing prices.';
COMMENT ON TABLE catalog.security IS
'Stable security identity; do not recreate on ticker rename. Products and ma'
'cro series have independent identities.';
COMMENT ON TABLE catalog.listing IS
'Dated tradable listing, exchange, market, currency and calendar; market bar'
's refer to listing identity.';
COMMENT ON TABLE data.universe_membership_interval IS
'Effective-dated membership facts. Acquisition failures and factor readiness'
' must not change this relation.';
COMMENT ON TABLE data.asset_dimension_head IS
'Purpose-independent asset/dimension current revision pointer; historical ru'
'ns pin immutable revisions.';
COMMENT ON TABLE data.asset_pool_release IS
'Legacy consumer input bundle retained for compatibility and frozen evidence'
'. Not a second owner of asset facts.';
COMMENT ON TABLE data.research_asset_state_interval IS
'Legacy derived research eligibility/execution state; not authoritative pool'
' membership.';
COMMENT ON TABLE data.production_eligibility_snapshot IS
'Legacy derived current eligibility; not authoritative pool membership.';
COMMENT ON TABLE data.source_snapshot IS
'Observed source response and acquisition provenance; observation time need '
'not equal source effective date.';
COMMENT ON TABLE product.research_evidence IS
'Permanent evidence captured on promotion to a product, not storage for ever'
'y temporary experiment.';
""")


def downgrade():
    raise RuntimeError("Retain product-owned membership; restore a verified baseline")
