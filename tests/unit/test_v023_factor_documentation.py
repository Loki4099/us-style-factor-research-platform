from __future__ import annotations

from collections import Counter

from style_rotation.v023.factor_documentation import (
    formula_display_document,
    operator_explanation,
    research_taxonomy,
)
from style_rotation.v023.factor_library_api import factor_construction_graph
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest


def test_every_factor_has_deterministic_readable_formula_and_taxonomy() -> None:
    manifest = build_factor_library_manifest()

    documents = tuple(formula_display_document(item) for item in manifest.definitions)
    taxonomies = tuple(research_taxonomy(item) for item in manifest.definitions)

    assert len(documents) == len(taxonomies) == 215
    assert all(item.formula_plain.strip() for item in documents)
    assert all(item.raw_formula_plain.strip() for item in documents)
    assert all(item.formula_steps for item in documents)
    assert all(len(item.display_fingerprint) == 64 for item in documents)
    assert all(len(item.documentation_fingerprint) == 64 for item in taxonomies)


def test_every_registered_operator_has_a_human_explanation() -> None:
    manifest = build_factor_library_manifest()

    for spec in manifest.operator_registry:
        assert not operator_explanation(spec.operator_key, True).startswith("应用算子")
        assert not operator_explanation(spec.operator_key, False).startswith("Apply operator")


def test_alpha157_research_taxonomy_matches_frozen_six_by_twelve_counts() -> None:
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
    )
    taxonomies = tuple(research_taxonomy(item) for item in definitions)

    assert len(definitions) == 157
    assert len({item.primary_dimension_key for item in taxonomies}) == 6
    assert len({item.subdimension_key for item in taxonomies}) == 12
    assert Counter(item.subdimension_key for item in taxonomies) == {
        "candlestick_geometry": 9,
        "current_ohlc_position": 3,
        "relative_trend": 10,
        "linear_trend_fit": 15,
        "extrema_timing": 15,
        "range_position": 30,
        "direction_frequency": 15,
        "price_change_intensity": 15,
        "price_level_dispersion": 5,
        "price_volume_relation": 15,
        "volume_level_dispersion": 10,
        "volume_change_intensity": 15,
    }


def test_formula_compiler_expands_fields_and_flags_easy_misread_families() -> None:
    definitions = {item.definition_id: item for item in build_factor_library_manifest().definitions}
    kmid = definitions["qlib.v0_9_7.KMID"]
    roc = next(item for item in definitions.values() if item.family_key == "ROC")

    kmid_formula = formula_display_document(kmid)
    roc_taxonomy = research_taxonomy(roc)

    assert "Cₜ" in kmid_formula.formula_plain
    assert "Oₜ" in kmid_formula.formula_plain
    assert {item.symbol for item in kmid_formula.symbol_legend} == {"Cₜ", "Oₜ"}
    assert roc_taxonomy.caveats_zh
    assert "不是常见" in roc_taxonomy.caveats_zh[0]


def test_construction_graph_keeps_stable_shared_nodes_and_variable_depth() -> None:
    graph = factor_construction_graph("qlib.v0_9_7.KMID2")

    assert graph.nodes[0].role == "terminal"
    assert graph.nodes[0].node_fingerprint == graph.root_fingerprint
    assert {item.role for item in graph.nodes} == {"terminal", "intermediate", "input"}
    assert max(item.depth for item in graph.nodes) >= 2
    assert len({item.node_fingerprint for item in graph.nodes}) == len(graph.nodes)
    assert all(
        item.parent_fingerprint in {node.node_fingerprint for node in graph.nodes}
        and item.child_fingerprint in {node.node_fingerprint for node in graph.nodes}
        for item in graph.edges
    )


def test_score_view_is_bound_after_raw_path_without_replacing_stored_terminal() -> None:
    definitions = {
        item.definition_id: item for item in build_factor_library_manifest().definitions
    }
    definition = definitions["xs.XS007_ST_REV_21"]

    document = formula_display_document(definition)
    graph = factor_construction_graph(definition.definition_id)

    assert definition.stored_terminal == "raw"
    assert document.formula_plain == document.raw_formula_plain
    assert document.research_view_formula_plain is not None
    assert "raw_factor_value" not in document.research_view_formula_plain
    assert graph.root_fingerprint == graph.raw_root_fingerprint
    assert graph.stored_terminal_fingerprint == graph.raw_root_fingerprint
    assert graph.research_view_root_fingerprint not in {None, graph.raw_root_fingerprint}
    assert graph.research_view_binding == "raw_factor_value_binds_raw_root"
    assert {
        role
        for node in graph.nodes
        for role in node.root_roles
    } == {"raw", "research_view", "stored_terminal"}


def test_construction_diagnostics_require_asset_panel_runtime_values() -> None:
    manifest = build_factor_library_manifest()
    context_definition = next(
        item for item in manifest.definitions if item.namespace == "context"
    )

    graph = factor_construction_graph(context_definition.definition_id)

    assert graph.nodes
    assert not any(node.diagnostic_eligible for node in graph.nodes)
    assert all(node.diagnostic_types == () for node in graph.nodes)
    assert all(node.operator_semantic_version >= 1 for node in graph.nodes)
    assert all(node.known_at == context_definition.known_at for node in graph.nodes)
