from pathlib import Path


def test_dataset_overlay_migration_keeps_base_rows_and_replaces_overlap() -> None:
    source = Path(
        "migrations/versions/20260828_172_v023_dataset_overlay.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_172_dataset_overlay"' in source
    assert 'down_revision = "20260828_171_product_reco"' in source
    assert "CREATE TABLE data.v023_dataset_overlay_binding" in source
    assert "CREATE VIEW data.v023_resolved_daily_bar" in source
    assert "replacement.dataset_publication_id IS NULL" in source


def test_dataset_overlay_performance_migration_prunes_pre_overlay_rows() -> None:
    source = Path(
        "migrations/versions/20260828_173_v023_dataset_overlay_perf.py"
    ).read_text(encoding="utf-8")

    assert 'revision = "20260828_173_overlay_perf"' in source
    assert 'down_revision = "20260828_172_dataset_overlay"' in source
    assert "base.session_date<binding.overlay_start" in source
    assert "base.session_date>=binding.overlay_start" in source
    assert "CREATE INDEX ix_v023_dataset_overlay_binding_base" in source
