from __future__ import annotations

from style_rotation.aggregation.contracts import (
    AggregationV2CompileRequest,
    aggregation_v2_catalog_document,
    compile_aggregation_v2,
)
from style_rotation.v023.factor_library_api import FeaturePackCompileRequest


def test_aggregation_v2_catalog_matches_runtime_capacity() -> None:
    catalog = aggregation_v2_catalog_document()

    assert catalog["feature_schema_version_number"] == 2
    assert catalog["maximum_inputs"] == 256
    assert catalog["preprocessing_scope"] == "train_fold_only"
    assert len(catalog["families"]) == 5


def test_full_stock_pack_compiles_to_ordered_fold_local_aggregation() -> None:
    compiled = compile_aggregation_v2(
        AggregationV2CompileRequest(
            asset_type="stock",
            family_key="ridge_cross_sectional_regression",
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ridge_v1",
        ),
        feature_selection_request=FeaturePackCompileRequest(
            asset_type="stock",
            pack_keys=("stock_research_196",),
        ),
    )

    assert len(compiled.ordered_definition_ids) == 196
    assert len(compiled.ordered_stage3_occurrences) == 196
    assert compiled.model_feature_schema.maximum_inputs == 256
    assert compiled.preprocessing_scope == "train_fold_only"
