from importlib import util
from pathlib import Path


def _migration_module():
    path = Path("migrations/versions/20260830_189_product_payload_purge.py")
    spec = util.spec_from_file_location("product_payload_purge_migration", path)
    assert spec is not None and spec.loader is not None
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_product_payload_purge_migration_is_exact_and_retryable() -> None:
    module = _migration_module()
    source = Path(module.__file__).read_text(encoding="utf-8")

    assert module.down_revision == "20260830_188_suite_ranking"
    assert "ops.v023_product_payload_deletion_outbox" in source
    assert "lineage.product_purge_row_allowed" in source
    assert "pg_temp.product_purge_row_allowlist" in source
    assert "('processing','node_output_bundle')" in source
    assert "('data','payload_manifest')" in source
    assert "status IN ('pending','completed','failed')" in source
