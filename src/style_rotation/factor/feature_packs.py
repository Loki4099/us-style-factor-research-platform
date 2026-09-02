from __future__ import annotations

from collections import Counter
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_catalog import build_factor_library_manifest
from style_rotation.factor.library_contracts import FactorDefinition, StrictModel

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
    context_broadcast_definition_ids: tuple[str, ...] = ()
    interactions: tuple[ModelInteractionSpec, ...] = ()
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
        interaction_contexts = {
            item.context_definition_id for item in self.interactions
        }
        unknown_context = set(self.context_broadcast_definition_ids).difference(
            set(self.ordered_definition_ids) | interaction_contexts
        )
        if unknown_context:
            raise ValueError("Context broadcast definitions must be ordered model inputs")
        return self


class ModelInteractionSpec(StrictModel):
    operator: Literal["multiply"] = "multiply"
    asset_definition_id: str = Field(min_length=1)
    context_definition_id: str = Field(min_length=1)
    output_key: str = Field(min_length=1)
    interaction_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class CompiledFeaturePackSelection(StrictModel):
    """Compiler expansion that keeps every selected definition visible in lineage."""

    asset_type: AssetType
    selected_pack_keys: tuple[str, ...]
    explicit_definition_ids: tuple[str, ...]
    ordered_definition_ids: tuple[str, ...]
    ordered_stage3_occurrences: tuple[str, ...]
    defense_dependency_definition_ids: tuple[str, ...] = ()
    # Default keeps already-saved pre-interaction Draft payloads readable. New
    # compilations always freeze the complete physical materialization closure.
    materialized_definition_ids: tuple[str, ...] = ()
    interaction_source_mode: Literal["append", "interaction_only"] = "append"
    context_broadcast_policy: ContextBroadcastPolicy | None = None
    model_feature_schema: OrderedModelFeatureSchema
    selection_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ContextBroadcastPolicy(StrictModel):
    adapter: Literal["BroadcastContextToAssetPanel"] = "BroadcastContextToAssetPanel"
    source_axis: Literal["global_context"] = "global_context"
    target_axis: Literal["asset_panel"] = "asset_panel"
    membership: Literal["frozen_candidate_mask_at_session_close"] = (
        "frozen_candidate_mask_at_session_close"
    )
    known_at: Literal["session_close"] = "session_close"
    cross_session_fill: Literal[False] = False
    ordered_definition_ids: tuple[str, ...] = Field(min_length=1)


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
        _pack("market_context_20", "Market Context", context, common_assets),
    )


def expand_feature_packs(
    pack_keys: tuple[str, ...],
    *,
    asset_type: AssetType,
    explicit_definition_ids: tuple[str, ...] = (),
) -> tuple[str, ...]:
    definitions = {
        item.definition_id: item for item in build_factor_library_manifest().definitions
    }
    unknown_definitions = sorted(set(explicit_definition_ids) - set(definitions))
    if unknown_definitions:
        raise ValueError(f"unknown factor definitions: {unknown_definitions}")
    incompatible_definitions = sorted(
        definition_id
        for definition_id in explicit_definition_ids
        if definitions[definition_id].namespace != "context"
        and asset_type not in definitions[definition_id].applicable_asset_types
    )
    if incompatible_definitions:
        raise ValueError(
            f"factor definitions are incompatible with {asset_type}: "
            f"{incompatible_definitions}"
        )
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
    *,
    broadcast_context: bool = False,
    interactions: tuple[ModelInteractionSpec, ...] = (),
    interaction_source_mode: Literal["append", "interaction_only"] = "append",
) -> OrderedModelFeatureSchema:
    manifest = build_factor_library_manifest()
    definitions = {item.definition_id: item for item in manifest.definitions}
    unknown = sorted(set(definition_ids) - set(definitions))
    if unknown:
        raise ValueError(f"unknown factor definitions: {unknown}")
    contexts = [key for key in definition_ids if definitions[key].namespace == "context"]
    if contexts and not broadcast_context:
        raise ValueError(
            "Context definitions require an explicit BroadcastContextToAssetPanel adapter"
        )
    interaction_sources = {
        key
        for item in interactions
        for key in (item.asset_definition_id, item.context_definition_id)
    }
    if not interaction_sources.issubset(definition_ids):
        raise ValueError("Interaction sources must belong to the selected Factor closure")
    for item in interactions:
        if definitions[item.asset_definition_id].namespace == "context":
            raise ValueError("Interaction asset source must be an Asset Factor")
        if definitions[item.context_definition_id].namespace != "context":
            raise ValueError("Interaction context source must be Market Context")
    direct_ids = (
        definition_ids
        if interaction_source_mode == "append"
        else tuple(key for key in definition_ids if key not in interaction_sources)
    )
    ordered_feature_keys = direct_ids + tuple(item.output_key for item in interactions)
    canonical = {
        "schema_version": "model_feature_numeric_float64_v1",
        "ordered_definition_ids": ordered_feature_keys,
        "preprocessing_scope": "train_fold_only",
        "maximum_inputs": MAXIMUM_V023_MODEL_FEATURES,
        "interaction_source_mode": interaction_source_mode,
        "interactions": tuple(item.model_dump(mode="json") for item in interactions),
    }
    if contexts:
        canonical["context_broadcast_definition_ids"] = tuple(contexts)
    return OrderedModelFeatureSchema(
        ordered_definition_ids=ordered_feature_keys,
        context_broadcast_definition_ids=tuple(contexts),
        interactions=interactions,
        schema_fingerprint=sha256_hexdigest(canonical),
    )


def compile_feature_pack_selection(
    pack_keys: tuple[str, ...],
    *,
    asset_type: AssetType,
    explicit_definition_ids: tuple[str, ...] = (),
    broadcast_context: bool = False,
    defense_dependency_definition_ids: tuple[str, ...] = (),
    interaction_pairs: tuple[tuple[str, str], ...] = (),
    interaction_source_mode: Literal["append", "interaction_only"] = "append",
) -> CompiledFeaturePackSelection:
    model_ordered = expand_feature_packs(
        pack_keys,
        asset_type=asset_type,
        explicit_definition_ids=explicit_definition_ids,
    )
    definitions = {
        item.definition_id: item for item in build_factor_library_manifest().definitions
    }
    unknown_dependencies = sorted(
        set(defense_dependency_definition_ids).difference(definitions)
    )
    if unknown_dependencies:
        raise ValueError(f"unknown defense dependency definitions: {unknown_dependencies}")
    non_context_dependencies = sorted(
        key
        for key in defense_dependency_definition_ids
        if definitions[key].namespace != "context"
    )
    if non_context_dependencies:
        raise ValueError("Defense dependencies must be canonical Context definitions")
    defense_dependencies = tuple(dict.fromkeys(defense_dependency_definition_ids))
    ordered = tuple(dict.fromkeys(model_ordered + defense_dependencies))
    interactions = tuple(_interaction(asset, context) for asset, context in interaction_pairs)
    if len({item.output_key for item in interactions}) != len(interactions):
        raise ValueError("Duplicate model interaction pairs are not allowed")
    schema = build_ordered_model_feature_schema(
        model_ordered,
        broadcast_context=broadcast_context,
        interactions=interactions,
        interaction_source_mode=interaction_source_mode,
    )
    context_ids = schema.context_broadcast_definition_ids
    policy = (
        ContextBroadcastPolicy(ordered_definition_ids=context_ids)
        if context_ids
        else None
    )
    context_set = set(context_ids)
    defense_only = set(defense_dependencies).difference(model_ordered)
    occurrences = tuple(
        (
            f"{definition_id}@DefenseDependency@3"
            if definition_id in defense_only
            else f"{definition_id}@BroadcastContextToAssetPanel@3"
            if definition_id in context_set
            else f"{definition_id}@3"
        )
        for definition_id in ordered
    )
    materialized = ordered + tuple(item.output_key for item in interactions)
    canonical = {
        "asset_type": asset_type,
        "selected_pack_keys": pack_keys,
        "explicit_definition_ids": explicit_definition_ids,
        "ordered_definition_ids": ordered,
        "ordered_stage3_occurrences": occurrences,
        "defense_dependency_definition_ids": defense_dependencies,
        "materialized_definition_ids": materialized,
        "interaction_source_mode": interaction_source_mode,
        "interactions": tuple(item.model_dump(mode="json") for item in interactions),
        "model_feature_schema_fingerprint": schema.schema_fingerprint,
        "context_broadcast_policy": (
            policy.model_dump(mode="json") if policy is not None else None
        ),
    }
    return CompiledFeaturePackSelection(
        asset_type=asset_type,
        selected_pack_keys=pack_keys,
        explicit_definition_ids=explicit_definition_ids,
        ordered_definition_ids=ordered,
        ordered_stage3_occurrences=occurrences,
        defense_dependency_definition_ids=defense_dependencies,
        materialized_definition_ids=materialized,
        interaction_source_mode=interaction_source_mode,
        context_broadcast_policy=policy,
        model_feature_schema=schema,
        selection_fingerprint=sha256_hexdigest(canonical),
    )


def _interaction(asset_definition_id: str, context_definition_id: str) -> ModelInteractionSpec:
    semantic = {
        "operator": "multiply",
        "asset_definition_id": asset_definition_id,
        "context_definition_id": context_definition_id,
    }
    output_key = f"interaction.mul({asset_definition_id},{context_definition_id})"
    return ModelInteractionSpec(
        operator="multiply",
        asset_definition_id=asset_definition_id,
        context_definition_id=context_definition_id,
        output_key=output_key,
        interaction_fingerprint=sha256_hexdigest(semantic),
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
