from __future__ import annotations

from collections import Counter
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v023.contracts import FactorDefinition, StrictModel
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest

AssetType = Literal["stock", "adr", "etf", "etp"]
MAXIMUM_V023_MODEL_FEATURES = 256


class FeaturePack(StrictModel):
    pack_key: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    applicable_asset_types: tuple[AssetType, ...]
    ordered_definition_ids: tuple[str, ...] = Field(min_length=1)
    pack_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class OrderedModelFeatureSchema(StrictModel):
    schema_version: Literal["model_feature_numeric_float64_v1"] = (
        "model_feature_numeric_float64_v1"
    )
    ordered_definition_ids: tuple[str, ...] = Field(min_length=1)
    preprocessing_scope: Literal["train_fold_only"] = "train_fold_only"
    maximum_inputs: Literal[256] = 256
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_features(self) -> Self:
        if len(self.ordered_definition_ids) > self.maximum_inputs:
            raise ValueError("v0.23 model feature schema accepts at most 256 inputs")
        duplicates = [
            key
            for key, count in Counter(self.ordered_definition_ids).items()
            if count > 1
        ]
        if duplicates:
            raise ValueError(f"duplicate model feature definitions: {duplicates}")
        return self


class CompiledFeaturePackSelection(StrictModel):
    """Compiler expansion that keeps every selected definition visible in lineage."""

    asset_type: AssetType
    selected_pack_keys: tuple[str, ...]
    explicit_definition_ids: tuple[str, ...]
    ordered_definition_ids: tuple[str, ...]
    ordered_stage3_occurrences: tuple[str, ...]
    model_feature_schema: OrderedModelFeatureSchema
    selection_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def build_feature_packs() -> tuple[FeaturePack, ...]:
    definitions = build_factor_library_manifest().definitions
    core = _ids(definitions, "core")
    alpha = _ids(definitions, "qlib_alpha158_no_vwap_v0_9_7")
    xs = _ids(definitions, "xs")
    context = _ids(definitions, "context")
    alpha_candlestick = tuple(
        key for key in alpha if key.rsplit(".", 1)[1] in _CANDLESTICK
    )
    volume_set = {
        item.definition_id
        for item in definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
        and item.family_key in _VOLUME_FAMILIES
    }
    alpha_volume = tuple(key for key in alpha if key in volume_set)
    alpha_price = tuple(
        key for key in alpha if key not in set(alpha_candlestick + alpha_volume)
    )
    common_assets: tuple[AssetType, ...] = ("stock", "adr", "etf", "etp")
    return (
        _pack("core_technical_28", "Core technical 28", core, common_assets),
        _pack("alpha157_no_vwap", "Qlib Alpha157 no-VWAP", alpha, common_assets),
        _pack("alpha_candlestick_12", "Alpha candlestick 12", alpha_candlestick, common_assets),
        _pack("alpha_price_rolling_115", "Alpha price rolling 115", alpha_price, common_assets),
        _pack("alpha_volume_rolling_30", "Alpha volume rolling 30", alpha_volume, common_assets),
        _pack("xs_market_11", "Cross-sectional market 11", xs, ("stock", "adr")),
        _pack("etf_research_185", "ETF research 185", core + alpha, ("etf", "etp")),
        _pack("stock_research_196", "Stock research 196", core + alpha + xs, ("stock", "adr")),
        _pack("market_context_19", "Market Context 19", context, common_assets),
    )


def expand_feature_packs(
    pack_keys: tuple[str, ...],
    *,
    asset_type: AssetType,
    explicit_definition_ids: tuple[str, ...] = (),
) -> tuple[str, ...]:
    packs = {item.pack_key: item for item in build_feature_packs()}
    unknown = sorted(set(pack_keys) - set(packs))
    if unknown:
        raise ValueError(f"unknown feature packs: {unknown}")
    ordered: list[str] = list(explicit_definition_ids)
    for pack_key in pack_keys:
        pack = packs[pack_key]
        if asset_type not in pack.applicable_asset_types:
            raise ValueError(f"feature pack {pack_key} is incompatible with {asset_type}")
        ordered.extend(pack.ordered_definition_ids)
    return tuple(dict.fromkeys(ordered))


def build_ordered_model_feature_schema(
    definition_ids: tuple[str, ...],
) -> OrderedModelFeatureSchema:
    manifest = build_factor_library_manifest()
    definitions = {item.definition_id: item for item in manifest.definitions}
    unknown = sorted(set(definition_ids) - set(definitions))
    if unknown:
        raise ValueError(f"unknown factor definitions: {unknown}")
    contexts = [key for key in definition_ids if definitions[key].namespace == "context"]
    if contexts:
        raise ValueError(
            "Context definitions require an explicit BroadcastContextToAssetPanel adapter"
        )
    canonical = {
        "schema_version": "model_feature_numeric_float64_v1",
        "ordered_definition_ids": definition_ids,
        "preprocessing_scope": "train_fold_only",
        "maximum_inputs": MAXIMUM_V023_MODEL_FEATURES,
    }
    return OrderedModelFeatureSchema(
        ordered_definition_ids=definition_ids,
        schema_fingerprint=sha256_hexdigest(canonical),
    )


def compile_feature_pack_selection(
    pack_keys: tuple[str, ...],
    *,
    asset_type: AssetType,
    explicit_definition_ids: tuple[str, ...] = (),
) -> CompiledFeaturePackSelection:
    ordered = expand_feature_packs(
        pack_keys,
        asset_type=asset_type,
        explicit_definition_ids=explicit_definition_ids,
    )
    schema = build_ordered_model_feature_schema(ordered)
    occurrences = tuple(f"{definition_id}@3" for definition_id in ordered)
    canonical = {
        "asset_type": asset_type,
        "selected_pack_keys": pack_keys,
        "explicit_definition_ids": explicit_definition_ids,
        "ordered_definition_ids": ordered,
        "ordered_stage3_occurrences": occurrences,
        "model_feature_schema_fingerprint": schema.schema_fingerprint,
    }
    return CompiledFeaturePackSelection(
        asset_type=asset_type,
        selected_pack_keys=pack_keys,
        explicit_definition_ids=explicit_definition_ids,
        ordered_definition_ids=ordered,
        ordered_stage3_occurrences=occurrences,
        model_feature_schema=schema,
        selection_fingerprint=sha256_hexdigest(canonical),
    )


def _ids(definitions: tuple[FactorDefinition, ...], namespace: str) -> tuple[str, ...]:
    return tuple(item.definition_id for item in definitions if item.namespace == namespace)


def _pack(
    key: str,
    name: str,
    definitions: tuple[str, ...],
    assets: tuple[AssetType, ...],
) -> FeaturePack:
    canonical = {
        "pack_key": key,
        "ordered_definition_ids": definitions,
        "applicable_asset_types": assets,
    }
    return FeaturePack(
        pack_key=key,
        name=name,
        description="UI/compiler macro that expands to ordered definitions with complete lineage.",
        applicable_asset_types=assets,
        ordered_definition_ids=definitions,
        pack_fingerprint=sha256_hexdigest(canonical),
    )


_CANDLESTICK = {
    "KMID", "KLEN", "KMID2", "KUP", "KUP2", "KLOW", "KLOW2",
    "KSFT", "KSFT2", "OPEN0", "HIGH0", "LOW0",
}

_VOLUME_FAMILIES = {
    "VMA", "VSTD", "WVMA", "VSUMP", "VSUMN", "VSUMD", "VOLUME",
    "VROC", "VRSQR", "VCORR",
}
