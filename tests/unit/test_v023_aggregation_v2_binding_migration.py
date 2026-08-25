from pathlib import Path


def test_aggregation_v2_binding_migration_is_append_only() -> None:
    source = Path(
        "migrations/versions/20260825_152_v023_aggregation_v2_binding.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260825_151_v023_graph_factor"' in source
    assert "CREATE TABLE workspace.v023_compiled_aggregation_v2_binding" in source
    assert "compiled_aggregation_instance_id,member_ordinal" in source
    assert "trg_v023_compiled_aggregation_v2_binding_append_only" in source
    assert "cannot be downgraded" in source
