from pathlib import Path


def test_v023_feature_schema_binding_uses_factor_definition_order() -> None:
    migration = Path(
        "migrations/versions/20260825_155_v023_schema_binding_v2.py"
    ).read_text(encoding="utf-8")

    assert "CREATE OR REPLACE FUNCTION" in migration
    assert "schema_version=2" in migration
    assert "aggregation_document->'ordered_definition_ids'" in migration
    assert "schema_version NOT IN (1,2)" in migration
    assert "variant.variant_key" in migration
