from __future__ import annotations

import importlib.util
from pathlib import Path


def _migration_source() -> str:
    root = Path(__file__).resolve().parents[2]
    return (root / "migrations/versions/20260826_162_v023_daily_refresh_node_diag.py").read_text(
        encoding="utf-8"
    )


def test_refresh_diagnostic_migration_appends_current_head_and_has_required_objects() -> None:
    source = _migration_source()

    assert 'down_revision = "20260826_161_v023_p00_defense"' in source
    for table in (
        "v023_refresh_scope_snapshot",
        "v023_data_refresh_run",
        "v023_data_refresh_attempt",
        "v023_dataset_revision_manifest",
        "v023_dataset_revision_partition",
        "v023_dataset_channel_activation",
        "v023_construction_snapshot",
        "v023_processing_node_bundle",
        "v023_processing_diagnostic_job",
        "v023_processing_diagnostic_set",
        "v023_processing_node_diagnostic_summary",
        "v023_processing_edge_diagnostic",
    ):
        assert "CREATE TABLE" in source and table in source


def test_refresh_diagnostic_migration_is_importable() -> None:
    root = Path(__file__).resolve().parents[2]
    path = root / "migrations/versions/20260826_162_v023_daily_refresh_node_diag.py"
    spec = importlib.util.spec_from_file_location("v023_refresh_diag_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "20260826_162_v023_refresh_diag"
