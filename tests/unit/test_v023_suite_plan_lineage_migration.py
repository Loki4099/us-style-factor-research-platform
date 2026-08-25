from pathlib import Path


def test_v023_suite_plan_lineage_counts_and_checks_materializations() -> None:
    migration = Path(
        "migrations/versions/20260825_156_v023_suite_plan_lineage.py"
    ).read_text(encoding="utf-8")

    assert "materialization_dependency_count" in migration
    assert "v023_signal_materialization_artifact_id" in migration
    assert "v023_factor_materialization_artifact_id" in migration
    assert "dependency.role='v023_signal_materialization'" in migration
    assert "dependency.role='v023_factor_materialization'" in migration
    assert "Suite Runtime Plan has incomplete typed dependency edges" in migration
