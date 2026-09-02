from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_factor_binding_reuse_migration_removes_artifact_uniqueness() -> None:
    source = (
        PROJECT_ROOT
        / "migrations/versions/20260826_158_v023_factor_binding_reuse.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260826_157_v023_native_graph"' in source
    assert "constraint_record.contype='u'" in source
    assert "ARRAY['factor_materialization_artifact_id']::name[]" in source
    assert "ix_v023_graph_factor_binding_artifact" in source
    assert "HAVING count(*) > 1" in source


def test_native_factor_runtime_resolves_raw_features_from_catalog_release() -> None:
    source = (
        PROJECT_ROOT / "src/style_rotation/runtime/representative_pipeline_runtime.py"
    ).read_text(encoding="utf-8")

    assert 'normalized_graph.get("factor_selection")' in source
    assert "component.catalog_release_id=:release" in source
    assert "variant.variant_key IN :raw_feature_keys" in source
    assert 'bindparam("raw_feature_keys", expanding=True)' in source


def test_native_calculation_context_trigger_uses_catalog_raw_features() -> None:
    source = (
        PROJECT_ROOT
        / "migrations/versions/20260826_159_v023_calc_context_raw_features.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260826_158_v023_factor_reuse"' in source
    assert "workspace.v023_compiled_aggregation_v2_binding" in source
    assert "workspace.v022_catalog_release_component" in source
    assert "'adjusted_close','close_raw','volume_raw'" in source
    assert "native_raw_feature_count<>3" in source


def test_every_native_factor_graph_can_bind_catalog_raw_features() -> None:
    migration = (
        PROJECT_ROOT / "migrations/versions/20260827_168_current_graph_intent.py"
    ).read_text(encoding="utf-8")
    runtime = (
        PROJECT_ROOT / "src/style_rotation/runtime/product_runtime_worker.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260827_167_v023_factor_calc"' in migration
    assert "pg_get_functiondef" in migration
    assert 'normalized_graph.get("factor_selection")' in runtime
    assert 'normalized_graph.get("v023_feature_selection")' not in runtime


def test_native_runtime_planner_allows_published_factor_route_without_occurrences() -> None:
    source = (
        PROJECT_ROOT / "src/style_rotation/runtime/suite_runtime_planner.py"
    ).read_text(encoding="utf-8")

    assert "workspace.v023_graph_factor_materialization_binding" in source
    assert "factor_materialization_published" in source
    assert "_has_native_v023_factor_selection" in source


def test_signal_binding_reuse_and_runtime_joins_are_graph_scoped() -> None:
    migration = (
        PROJECT_ROOT
        / "migrations/versions/20260826_160_v023_signal_binding_reuse.py"
    ).read_text(encoding="utf-8")
    runtime = (
        PROJECT_ROOT / "src/style_rotation/runtime/aggregation_work_runtime.py"
    ).read_text(encoding="utf-8")

    assert 'down_revision = "20260826_159_v023_calc_raw"' in migration
    assert "ARRAY['signal_materialization_artifact_id']::name[]" in migration
    assert "ix_v023_graph_signal_binding_artifact" in migration
    assert runtime.count(
        "binding.compiled_research_graph_id=\n                       "
        "graph_run.compiled_research_graph_id"
    ) >= 2
