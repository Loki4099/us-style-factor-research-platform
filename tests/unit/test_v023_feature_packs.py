from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from style_rotation.v023.feature_packs import (
    OrderedModelFeatureSchema,
    build_feature_packs,
    build_ordered_model_feature_schema,
    expand_feature_packs,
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


def test_checked_in_feature_pack_catalog_is_current() -> None:
    project = Path(__file__).resolve().parents[2]
    subprocess.run(
        [sys.executable, "scripts/build_v023_feature_packs.py", "--check"],
        cwd=project,
        check=True,
    )
