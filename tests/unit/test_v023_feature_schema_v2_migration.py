from pathlib import Path


def test_feature_schema_v2_migration_preserves_v1_and_allows_256_inputs() -> None:
    source = Path(
        "migrations/versions/20260825_154_v023_feature_schema_v2.py"
    ).read_text(encoding="utf-8")

    assert "version_number=1 AND input_count BETWEEN 1 AND 32" in source
    assert "version_number=2 AND input_count BETWEEN 1 AND 256" in source
    assert "20260825_153_v023_agg_v2_doc" in source
