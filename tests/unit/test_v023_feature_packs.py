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
    assert len(packs["market_context_20"].ordered_definition_ids) == 20
    assert packs["market_context_20"].name == "Market Context"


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
    context = expand_feature_packs(("market_context_20",), asset_type="stock")

    with pytest.raises(ValueError, match="BroadcastContextToAssetPanel"):
        build_ordered_model_feature_schema(context)


def test_context_pack_compiles_with_explicit_broadcast_lineage() -> None:
    compiled = compile_feature_pack_selection(
        ("core_technical_28", "market_context_20"),
        asset_type="stock",
        broadcast_context=True,
    )

    assert len(compiled.ordered_definition_ids) == 48
    assert compiled.context_broadcast_policy is not None
    assert compiled.context_broadcast_policy.cross_session_fill is False
    assert len(compiled.context_broadcast_policy.ordered_definition_ids) == 20
    assert compiled.model_feature_schema.context_broadcast_definition_ids == (
        compiled.context_broadcast_policy.ordered_definition_ids
    )
    assert all(
        "@BroadcastContextToAssetPanel@3" in occurrence
        for occurrence in compiled.ordered_stage3_occurrences[-20:]
    )


def test_p00_dependency_is_materialized_once_without_becoming_a_model_feature() -> None:
    definition_id = "context.RSP_SPY_REL_LOGRET_63"
    factor_only = compile_feature_pack_selection(
        (),
        asset_type="stock",
        explicit_definition_ids=("core.total_return.w252", definition_id),
        broadcast_context=True,
    )
    p00_only = compile_feature_pack_selection(
        (),
        asset_type="stock",
        explicit_definition_ids=("core.total_return.w252",),
        defense_dependency_definition_ids=(definition_id,),
    )
    both = compile_feature_pack_selection(
        (),
        asset_type="stock",
        explicit_definition_ids=("core.total_return.w252", definition_id),
        broadcast_context=True,
        defense_dependency_definition_ids=(definition_id,),
    )

    assert factor_only.defense_dependency_definition_ids == ()
    assert p00_only.ordered_definition_ids == (
        "core.total_return.w252",
        definition_id,
    )
    assert p00_only.model_feature_schema.ordered_definition_ids == (
        "core.total_return.w252",
    )
    assert p00_only.ordered_stage3_occurrences[-1].endswith("@DefenseDependency@3")
    assert both.ordered_definition_ids.count(definition_id) == 1
    assert both.model_feature_schema.ordered_definition_ids[-1] == definition_id
    assert both.defense_dependency_definition_ids == (definition_id,)


def test_asset_context_multiplication_freezes_derived_model_schema() -> None:
    context = "context.RSP_SPY_REL_LOGRET_63"
    resi5 = "qlib.v0_9_7.RESI5"
    resi60 = "qlib.v0_9_7.RESI60"
    compiled = compile_feature_pack_selection(
        (),
        asset_type="stock",
        explicit_definition_ids=(resi5, resi60, context),
        broadcast_context=True,
        interaction_pairs=((resi5, context), (resi60, context)),
        interaction_source_mode="interaction_only",
    )

    assert compiled.ordered_definition_ids == (resi5, resi60, context)
    assert len(compiled.model_feature_schema.interactions) == 2
    assert compiled.model_feature_schema.ordered_definition_ids == tuple(
        item.output_key for item in compiled.model_feature_schema.interactions
    )
    assert compiled.materialized_definition_ids == (
        resi5,
        resi60,
        context,
        *compiled.model_feature_schema.ordered_definition_ids,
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
