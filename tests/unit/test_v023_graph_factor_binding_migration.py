from pathlib import Path


def test_graph_factor_binding_migration_is_append_only_and_plan_pinned() -> None:
    source = Path(
        "migrations/versions/20260825_151_v023_graph_factor_binding.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260825_150_v023_graph_signal"' in source
    assert "CREATE TABLE workspace.v023_graph_factor_materialization_binding" in source
    assert "trg_v023_graph_factor_binding_append_only" in source
    assert "v023_factor_materialization_artifact_id" in source
    assert "cannot be downgraded" in source
