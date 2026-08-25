from pathlib import Path


def test_aggregation_v2_document_migration_freezes_runtime_document() -> None:
    source = Path(
        "migrations/versions/20260825_153_v023_aggregation_v2_document.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260825_152_v023_agg_v2_bind"' in source
    assert "ADD COLUMN aggregation_document jsonb NOT NULL" in source
    assert "ck_v023_aggregation_v2_document_fingerprint" in source
    assert "jsonb_array_length" in source
    assert "cannot be downgraded" in source
