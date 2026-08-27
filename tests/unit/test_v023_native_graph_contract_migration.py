from pathlib import Path

from style_rotation.v022.suite_runtime_planner import _has_native_v023_factor_selection


def test_native_graph_migration_allows_only_nonempty_v023_selection() -> None:
    source = Path(
        "migrations/versions/20260826_157_v023_native_graph_contract.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260825_156_v023_plan_lineage"' in source
    assert "ck_compiled_graph_occurrence_contract" in source
    assert "ordered_definition_ids" in source
    assert "occurrence_count = 0" in source


def test_native_v023_factor_selection_requires_unique_nonempty_ids() -> None:
    assert _has_native_v023_factor_selection(
        {"v023_feature_selection": {"ordered_definition_ids": ["alpha001", "alpha002"]}}
    )
    assert not _has_native_v023_factor_selection({})
    assert not _has_native_v023_factor_selection(
        {"v023_feature_selection": {"ordered_definition_ids": []}}
    )
    assert not _has_native_v023_factor_selection(
        {"v023_feature_selection": {"ordered_definition_ids": ["alpha001", "alpha001"]}}
    )
