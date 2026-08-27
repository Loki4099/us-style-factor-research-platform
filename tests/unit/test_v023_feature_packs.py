from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from style_rotation.factor.feature_packs import (
    OrderedModelFeatureSchema,
    build_feature_packs,
    build_ordered_model_feature_schema,
    compile_feature_pack_selection,
    expand_feature_packs,
)
from style_rotation.runtime.trainable_aggregation import FixedSessionTarget
from style_rotation.runtime.trainable_aggregation_work_runtime import (
    TrainableAggregationExecutionRequest,
    TrainableFeatureInput,
)


def test_feature_pack_counts_and_namespaces_are_frozen() -> None:
    packs = {item.pack_key: item for item in build_feature_packs()}

    assert len(packs["core_technical_28"].ordered_definition_ids) == 28
    assert len(packs["alpha157_no_vwap"].ordered_definition_ids) == 157
    assert len(packs["alpha_candlestick_12"].ordered_definition_ids) == 12
    assert len(packs["alpha_price_rolling_115"].ordered_definition_ids) == 115
    assert len(packs["alpha_volume_rolling_30"].ordered_definition_ids) == 30
    assert len(packs["xs_market_11"].ordered_definition_ids) == 11
    assert len(packs["etf_research_185"].ordered_definition_ids) == 185
    assert len(packs["stock_research_196"].ordered_definition_ids) == 196
    assert len(packs["market_context_19"].ordered_definition_ids) == 19


def test_pack_expansion_preserves_order_deduplicates_and_filters_asset_type() -> None:
    alpha = expand_feature_packs(("alpha157_no_vwap",), asset_type="etf")
    combined = expand_feature_packs(
        ("core_technical_28", "alpha157_no_vwap"),
        asset_type="etf",
        explicit_definition_ids=(alpha[0],),
    )

    assert len(combined) == 185
    assert combined[0] == alpha[0]
    with pytest.raises(ValueError, match="incompatible with etf"):
        expand_feature_packs(("xs_market_11",), asset_type="etf")


def test_aggregation_v2_accepts_196_features_and_rejects_257() -> None:
    stock = expand_feature_packs(("stock_research_196",), asset_type="stock")
    schema = build_ordered_model_feature_schema(stock)

    assert len(schema.ordered_definition_ids) == 196
    assert schema.maximum_inputs == 256
    with pytest.raises(ValueError, match="at most 256"):
        OrderedModelFeatureSchema(
            ordered_definition_ids=tuple(f"factor.{value}" for value in range(257)),
            schema_fingerprint="0" * 64,
        )


def test_context_requires_explicit_broadcast_adapter() -> None:
    context = expand_feature_packs(("market_context_19",), asset_type="stock")

    with pytest.raises(ValueError, match="BroadcastContextToAssetPanel"):
        build_ordered_model_feature_schema(context)


def test_context_pack_compiles_with_explicit_broadcast_lineage() -> None:
    compiled = compile_feature_pack_selection(
        ("core_technical_28", "market_context_19"),
        asset_type="stock",
        broadcast_context=True,
    )

    assert len(compiled.ordered_definition_ids) == 47
    assert compiled.context_broadcast_policy is not None
    assert compiled.context_broadcast_policy.cross_session_fill is False
    assert len(compiled.context_broadcast_policy.ordered_definition_ids) == 19
    assert compiled.model_feature_schema.context_broadcast_definition_ids == (
        compiled.context_broadcast_policy.ordered_definition_ids
    )
    assert all(
        "@BroadcastContextToAssetPanel@3" in occurrence
        for occurrence in compiled.ordered_stage3_occurrences[-19:]
    )


def test_pack_compiler_expands_etf_pack_to_ordered_stage3_lineage() -> None:
    compiled = compile_feature_pack_selection(
        ("etf_research_185",), asset_type="etf"
    )

    assert len(compiled.ordered_definition_ids) == 185
    assert compiled.ordered_stage3_occurrences == tuple(
        f"{key}@3" for key in compiled.ordered_definition_ids
    )
    assert compiled.model_feature_schema.maximum_inputs == 256
    assert compiled.model_feature_schema.preprocessing_scope == "train_fold_only"


def test_pack_compiler_keeps_explicit_features_first_and_deduplicates() -> None:
    compiled = compile_feature_pack_selection(
        ("core_technical_28",),
        asset_type="stock",
        explicit_definition_ids=("core.total_return.w5",),
    )

    assert compiled.ordered_definition_ids[0] == "core.total_return.w5"
    assert compiled.ordered_definition_ids.count("core.total_return.w5") == 1


def test_full_stock_pack_reaches_trainable_runtime_only_through_schema_v2() -> None:
    compiled = compile_feature_pack_selection(
        ("stock_research_196",), asset_type="stock"
    )
    inputs = tuple(
        TrainableFeatureInput(key, "f" * 64, ())
        for key in compiled.ordered_definition_ids
    )
    base = {
        "family_key": "ols_cross_sectional_regression",
        "target": FixedSessionTarget("forward_rank_h5", 5),
        "training_preset_key": "expanding",
        "training_preset_semantics": {},
        "feature_inputs": inputs,
        "security_keys_by_asset_id": {},
        "sessions": (),
        "adjusted_opens": (),
        "candidate_security_ids_by_date": {},
        "decision_cutoff_at_by_date": {},
        "training_start": date(2007, 1, 1),
        "prediction_start": date(2008, 1, 1),
        "prediction_end": date(2009, 1, 1),
    }

    request = TrainableAggregationExecutionRequest(
        **base, feature_schema_version_number=2
    )

    assert request.feature_schema_version_number == 2
    with pytest.raises(ValueError, match="32 Feature inputs"):
        TrainableAggregationExecutionRequest(**base)


def test_checked_in_feature_pack_catalog_is_current() -> None:
    project = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "scripts/build_v023_feature_packs.py", "--check"],
        cwd=project,
        check=True,
    )
