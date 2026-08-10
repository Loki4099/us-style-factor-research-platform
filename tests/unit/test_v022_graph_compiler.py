from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from style_rotation.v022.aggregation_runtime import (
    flat_equal_weight_mean,
    single_signal_identity,
)
from style_rotation.v022.dag import execution_fingerprint
from style_rotation.v022.graph import (
    AggregationSelection,
    AggregationSpec,
    DraftIntent,
    FeatureSelection,
    FeatureSpec,
    GraphCatalog,
    NodeInputSpec,
    NodeSpec,
    StrategySpec,
    compile_intent,
)

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64


def _catalog() -> GraphCatalog:
    features = {
        "close_raw": FeatureSpec("close_raw", str(uuid.uuid4()), 0, "numeric"),
        "return_1d": FeatureSpec(
            "return_1d", str(uuid.uuid4()), 1, "numeric", "return_node"
        ),
        "smoothed_return": FeatureSpec(
            "smoothed_return", str(uuid.uuid4()), 2, "numeric", "smooth_node"
        ),
        "ranked_return": FeatureSpec(
            "ranked_return", str(uuid.uuid4()), 3, "numeric", "rank_node"
        ),
    }
    nodes = {
        "return_node": NodeSpec(
            "return_node",
            str(uuid.uuid4()),
            1,
            ("return_1d",),
            (NodeInputSpec("close", "close_raw", 0),),
        ),
        "smooth_node": NodeSpec(
            "smooth_node",
            str(uuid.uuid4()),
            2,
            ("smoothed_return",),
            (NodeInputSpec("returns", "return_1d", 0),),
        ),
        "rank_node": NodeSpec(
            "rank_node",
            str(uuid.uuid4()),
            3,
            ("ranked_return",),
            (NodeInputSpec("signal", "smoothed_return", 0),),
        ),
    }
    aggregations = {
        "identity": AggregationSpec(
            "identity", str(uuid.uuid4()), "deterministic", "numeric", 1, 1
        ),
        "supervised": AggregationSpec(
            "supervised",
            str(uuid.uuid4()),
            "supervised",
            "numeric",
            1,
            10,
            ("default",),
            ("future_rank",),
            ("walk_forward",),
        ),
    }
    return GraphCatalog(
        features,
        nodes,
        aggregations,
        {"topk": StrategySpec(str(uuid.uuid4()), ("daily",))},
        {"ma200": str(uuid.uuid4())},
    )


def _intent(**changes: object) -> DraftIntent:
    payload: dict[str, object] = {
        "catalog_release_fingerprint": HASH_A,
        "asset_context_fingerprint": HASH_B,
        "resolved_data_binding_fingerprint": HASH_C,
        "frequency": "daily",
        "aggregation_inputs": ("ranked_return",),
        "explicit_features": (
            FeatureSelection(feature_key="close_raw", visible_stage=0),
            FeatureSelection(feature_key="ranked_return", visible_stage=3),
        ),
        "aggregations": (AggregationSelection(family_key="identity"),),
        "strategy_keys": ("topk",),
        "defense_keys": ("none",),
    }
    payload.update(changes)
    return DraftIntent.model_validate(payload)


def test_three_processing_nodes_expand_to_a_stable_human_defined_graph() -> None:
    catalog = _catalog()
    first = compile_intent(_intent(), catalog)
    reordered = compile_intent(
        _intent(explicit_features=tuple(reversed(_intent().explicit_features))), catalog
    )

    assert first.graph_fingerprint == reordered.graph_fingerprint
    assert [item.node_key for item in first.nodes] == [
        "return_node",
        "smooth_node",
        "rank_node",
    ]
    assert [(item.feature_key, item.stage_no) for item in first.occurrences] == [
        ("close_raw", 0),
        ("return_1d", 1),
        ("smoothed_return", 2),
        ("ranked_return", 3),
    ]
    assert len(first.aggregation_instances) == 1
    assert first.aggregation_instances[0].target_key is None
    assert first.aggregation_instances[0].training_preset_key is None


def test_raw_feature_is_projected_through_every_layer_without_skipping() -> None:
    catalog = _catalog()
    catalog.aggregations["identity"] = AggregationSpec(
        "identity", str(uuid.uuid4()), "deterministic", "numeric", 1, 1
    )
    result = compile_intent(
        _intent(
            aggregation_inputs=("close_raw",),
            explicit_features=(FeatureSelection(feature_key="close_raw", visible_stage=3),),
        ),
        catalog,
    )
    assert [(item.stage_no, item.production_kind) for item in result.occurrences] == [
        (0, "raw_input"),
        (1, "layer_projection"),
        (2, "layer_projection"),
        (3, "layer_projection"),
    ]


def test_deterministic_aggregation_rejects_target_axis() -> None:
    with pytest.raises(ValueError, match="cannot expand Target"):
        compile_intent(
            _intent(
                aggregations=(
                    AggregationSelection(family_key="identity", target_keys=("future_rank",)),
                )
            ),
            _catalog(),
        )


def test_supervised_axes_expand_only_when_declared() -> None:
    result = compile_intent(
        _intent(
            aggregations=(
                AggregationSelection(
                    family_key="supervised",
                    parameter_preset_keys=("default",),
                    target_keys=("future_rank",),
                    training_preset_keys=("walk_forward",),
                ),
            )
        ),
        _catalog(),
    )
    assert len(result.aggregation_instances) == 1
    assert result.aggregation_instances[0].target_key == "future_rank"


def test_minimal_deterministic_aggregation_and_execution_identity() -> None:
    assert single_signal_identity((Decimal("0.1"),)) == Decimal("0.1")
    assert flat_equal_weight_mean((Decimal("0.1"), Decimal("0.2"))) == Decimal(
        "0.150000000000000000"
    )
    assert flat_equal_weight_mean((Decimal("0.1"), None)) is None

    component = uuid.uuid4()
    manifest_a = uuid.uuid4()
    manifest_b = uuid.uuid4()
    common = {
        "component_version_id": component,
        "resolved_parameters": {},
        "resource_bindings": (),
        "requested_range": {"start": "2024-01-01"},
        "executor_version": "m2-v1",
        "environment_fingerprint": HASH_A,
        "determinism_policy": "deterministic",
        "cache_policy": "content_addressed",
        "payload_reader_contract": "parquet-v1",
    }
    first = execution_fingerprint(
        **common,
        ordered_input_manifests=(
            ("input", 0, manifest_a, HASH_B),
            ("input", 1, manifest_b, HASH_C),
        ),
    )
    reversed_inputs = execution_fingerprint(
        **common,
        ordered_input_manifests=(
            ("input", 0, manifest_b, HASH_C),
            ("input", 1, manifest_a, HASH_B),
        ),
    )
    assert first != reversed_inputs
