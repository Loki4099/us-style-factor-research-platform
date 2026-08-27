from pathlib import Path


def test_p00_explicit_candidate_universe_is_decoupled_from_allocation_registry() -> None:
    sql = Path(
        "migrations/versions/20260827_166_v023_p00_candidate_registry.py"
    ).read_text(encoding="utf-8")

    assert "supported_explicit_selection_groups" in sql
    assert "package_input_policy_value" in sql
    assert "? risk_selection_group_value" in sql
    new_guard = sql.split('_NEW_EXPLICIT_GUARD = """', 1)[1].split('"""', 1)[0]
    assert "binding.asset_registry_release_id" not in new_guard
    assert "binding.asset_registry_artifact_id" not in new_guard
