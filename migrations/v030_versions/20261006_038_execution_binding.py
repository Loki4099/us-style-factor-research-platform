"""Explicit deployment input migration; signed historical product evidence stays immutable."""

from alembic import op

revision = "20261006_038_execution_binding"
down_revision = "20261006_037_catalog_audit"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE product.execution_binding (
      product_version_id uuid NOT NULL REFERENCES product.product_version(product_version_id),
      contract_release_sha256 text NOT NULL CHECK(length(contract_release_sha256)=64),
      source_configuration_sha256 text NOT NULL CHECK(length(source_configuration_sha256)=64),
      configuration_document jsonb NOT NULL,
      binding_fingerprint text NOT NULL CHECK(length(binding_fingerprint)=64),
      created_at timestamptz NOT NULL DEFAULT now(),
      PRIMARY KEY(product_version_id,contract_release_sha256)
    )""")
    op.execute("""CREATE TRIGGER immutable_execution_binding BEFORE UPDATE OR DELETE
       ON product.execution_binding FOR EACH ROW
       EXECUTE FUNCTION ops.reject_immutable_mutation()""")


def downgrade():
    raise RuntimeError("Execution migration requires the verified offline backup")
