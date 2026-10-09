"""Candidate recommendation runs are revisions, not one mutable row per day."""

from alembic import op
from sqlalchemy import inspect

revision = "20260930_028_product_revisions"
down_revision = "20260930_027_listing_transfer"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if (
        bind.exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("product_revisions_require_candidate")
    for constraint in inspect(bind).get_unique_constraints("product_run", schema="ops"):
        if set(constraint["column_names"]) == {"product_version_id", "decision_session"}:
            op.drop_constraint(constraint["name"], "product_run", schema="ops", type_="unique")
    op.execute("""
ALTER TABLE ops.product_run ADD COLUMN input_document jsonb;
ALTER TABLE ops.product_run ADD COLUMN base_recommendation_id uuid
 REFERENCES product.recommendation(product_recommendation_id);
ALTER TABLE ops.product_run ADD CONSTRAINT product_run_input_object
 CHECK(input_document IS NULL OR jsonb_typeof(input_document)='object');
CREATE UNIQUE INDEX product_run_legacy_day ON ops.product_run(product_version_id,decision_session)
 WHERE input_document IS NULL;
CREATE INDEX product_run_revision_day ON ops.product_run(product_version_id,decision_session);
COMMENT ON COLUMN ops.product_run.input_document IS
 'Frozen candidate input identity. Null retains the legacy replay policy.';
""")


def downgrade():
    raise RuntimeError("Preserve published revisions; restore a verified baseline")
