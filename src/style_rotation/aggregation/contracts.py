from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.feature_packs import (
    MAXIMUM_V023_MODEL_FEATURES,
    AssetType,
    OrderedModelFeatureSchema,
)
from style_rotation.factor.library_api import (
    FeaturePackCompileRequest,
    compile_feature_pack_request,
)
from style_rotation.factor.library_contracts import StrictModel
from style_rotation.lineage.service import ArtifactService, DependencyInput, PublicationResult

AggregationFamilyKey = Literal[
    "ols_cross_sectional_regression",
    "ridge_cross_sectional_regression",
    "random_forest_cross_sectional_regression",
    "lightgbm_cross_sectional_regression",
    "xgboost_cross_sectional_regression",
]
TargetKey = Literal["forward_rank_h5", "forward_rank_h10", "forward_rank_h21"]
_CATALOG_VERSION_NUMBER = 230000

_IMPLEMENTATIONS: dict[AggregationFamilyKey, str] = {
    "ols_cross_sectional_regression": (
        "style_rotation.runtime.linear_trainable_aggregation.OrdinaryLeastSquaresAdapter"
    ),
    "ridge_cross_sectional_regression": (
        "style_rotation.runtime.linear_trainable_aggregation.RidgeRegressionAdapter"
    ),
    "random_forest_cross_sectional_regression": (
        "style_rotation.runtime.tree_trainable_aggregation.RandomForestRegressionAdapter"
    ),
    "lightgbm_cross_sectional_regression": (
        "style_rotation.runtime.lightgbm_trainable_aggregation.LightGbmRegressionAdapter"
    ),
    "xgboost_cross_sectional_regression": (
        "style_rotation.runtime.xgboost_trainable_aggregation.XGBoostRegressionAdapter"
    ),
}


class AggregationV2CompileRequest(StrictModel):
    asset_type: AssetType
    family_key: AggregationFamilyKey
    target_key: TargetKey
    training_preset_key: str = Field(min_length=1)


class CompiledAggregationV2(StrictModel):
    schema_version: Literal["v0.23.compiled_aggregation_v2.v1"] = (
        "v0.23.compiled_aggregation_v2.v1"
    )
    asset_type: AssetType
    family_key: AggregationFamilyKey
    implementation_key: str
    target_key: TargetKey
    training_preset_key: str
    feature_selection_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    ordered_definition_ids: tuple[str, ...]
    ordered_stage3_occurrences: tuple[str, ...]
    model_feature_schema: OrderedModelFeatureSchema
    preprocessing_scope: Literal["train_fold_only"] = "train_fold_only"
    aggregation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def aggregation_v2_catalog_document() -> dict[str, object]:
    return {
        "schema_version": "v0.23.aggregation_v2_catalog.v1",
        "catalog_version": "0.23.0",
        "feature_schema_version_number": 2,
        "input_payload_contract": "model_feature_numeric_float64_v1",
        "maximum_inputs": MAXIMUM_V023_MODEL_FEATURES,
        "ordering_policy": "explicit_input_order",
        "preprocessing_scope": "train_fold_only",
        "missing_policy": "complete_case_fail_closed",
        "oof_required": True,
        "random_split_allowed": False,
        "targets": ("forward_rank_h5", "forward_rank_h10", "forward_rank_h21"),
        "families": tuple(
            {
                "family_key": family_key,
                "implementation_key": implementation_key,
                "execution_mode": "supervised",
                "minimum_inputs": 1,
                "maximum_inputs": MAXIMUM_V023_MODEL_FEATURES,
            }
            for family_key, implementation_key in _IMPLEMENTATIONS.items()
        ),
    }


def compile_aggregation_v2(
    request: AggregationV2CompileRequest,
    *,
    feature_selection_request: FeaturePackCompileRequest,
) -> CompiledAggregationV2:
    selection = compile_feature_pack_request(feature_selection_request)
    if request.asset_type != selection.asset_type:
        raise ValueError("Aggregation and Feature Selection asset types must match")
    schema = selection.model_feature_schema
    model_definition_ids = schema.ordered_definition_ids
    model_definition_set = set(model_definition_ids)
    model_occurrences = tuple(
        occurrence
        for definition_id, occurrence in zip(
            selection.ordered_definition_ids,
            selection.ordered_stage3_occurrences,
            strict=True,
        )
        if definition_id in model_definition_set
    )
    if schema.preprocessing_scope != "train_fold_only":
        raise ValueError("Aggregation v2 preprocessing must remain inside each train fold")
    canonical = {
        "schema_version": "v0.23.compiled_aggregation_v2.v1",
        "asset_type": request.asset_type,
        "family_key": request.family_key,
        "implementation_key": _IMPLEMENTATIONS[request.family_key],
        "target_key": request.target_key,
        "training_preset_key": request.training_preset_key,
        "feature_selection_fingerprint": selection.selection_fingerprint,
        "ordered_definition_ids": model_definition_ids,
        "ordered_stage3_occurrences": model_occurrences,
        "model_feature_schema": schema.model_dump(mode="json"),
        "preprocessing_scope": "train_fold_only",
    }
    return CompiledAggregationV2(
        asset_type=request.asset_type,
        family_key=request.family_key,
        implementation_key=_IMPLEMENTATIONS[request.family_key],
        target_key=request.target_key,
        training_preset_key=request.training_preset_key,
        feature_selection_fingerprint=selection.selection_fingerprint,
        ordered_definition_ids=model_definition_ids,
        ordered_stage3_occurrences=model_occurrences,
        model_feature_schema=schema,
        aggregation_fingerprint=sha256_hexdigest(canonical),
    )


def publish_aggregation_v2_catalog(engine: Engine) -> PublicationResult:
    document = aggregation_v2_catalog_document()
    with engine.connect() as connection:
        pack_artifact_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_feature_pack_release' AND "
                "version_number=:version AND status='published'"
            ),
            {"version": _CATALOG_VERSION_NUMBER},
        ).scalar_one_or_none()
    if pack_artifact_id is None:
        raise ValueError("Publish the v0.23 Feature Packs before Aggregation v2")
    return ArtifactService(engine).publish(
        artifact_type="v023_aggregation_v2_release",
        artifact_key="supervised_raw_feature_aggregation",
        version_number=_CATALOG_VERSION_NUMBER,
        semantic_payload=document,
        content_payload=document,
        dependencies=(DependencyInput(pack_artifact_id, "feature_pack_catalog", 0),),
        reason="publish v0.23 supervised raw-feature Aggregation v2",
        deterministic_artifact_id=True,
    )


def publish_compiled_aggregation_v2(
    engine: Engine,
    request: AggregationV2CompileRequest,
    *,
    feature_selection_request: FeaturePackCompileRequest,
) -> PublicationResult:
    compiled = compile_aggregation_v2(
        request,
        feature_selection_request=feature_selection_request,
    )
    with engine.connect() as connection:
        catalog_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_aggregation_v2_release' AND "
                "version_number=:version AND status='published'"
            ),
            {"version": _CATALOG_VERSION_NUMBER},
        ).scalar_one_or_none()
        selection_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_compiled_feature_selection' AND "
                "artifact_key=:key AND version_number=1 AND status='published'"
            ),
            {"key": compiled.feature_selection_fingerprint},
        ).scalar_one_or_none()
    if catalog_id is None:
        raise ValueError("Publish the v0.23 Aggregation v2 catalog first")
    if selection_id is None:
        raise ValueError("Publish the exact v0.23 Feature Selection first")
    document = compiled.model_dump(mode="json")
    return ArtifactService(engine).publish(
        artifact_type="v023_compiled_aggregation_v2",
        artifact_key=compiled.aggregation_fingerprint,
        version_number=1,
        semantic_payload=document,
        content_payload=document,
        dependencies=(
            DependencyInput(catalog_id, "aggregation_v2_catalog", 0),
            DependencyInput(selection_id, "compiled_feature_selection", 0),
        ),
        reason="publish compiled v0.23 supervised Aggregation v2",
        deterministic_artifact_id=True,
    )
