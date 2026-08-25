from __future__ import annotations

from collections import defaultdict
from typing import Literal

from pydantic import Field

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v023.contracts import StrictModel
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest
from style_rotation.v023.feature_packs import (
    AssetType,
    CompiledFeaturePackSelection,
    FeaturePack,
    build_feature_packs,
    compile_feature_pack_selection,
)

Namespace = Literal["core", "qlib_alpha158_no_vwap_v0_9_7", "xs", "context"]


class FactorDefinitionSummary(StrictModel):
    definition_id: str
    display_name: str
    namespace: Namespace
    family_key: str
    applicable_asset_types: tuple[str, ...]
    entity_axis: str
    numeric_contract: str
    known_at: str
    required_history_sessions: int
    research_status: str
    deployment_status: str
    direction: str
    pack_keys: tuple[str, ...]
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorLibraryPage(StrictModel):
    catalog_version: Literal["0.23.0"] = "0.23.0"
    total_count: int
    offset: int
    limit: int
    items: tuple[FactorDefinitionSummary, ...]
    library_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FeaturePackCatalog(StrictModel):
    catalog_version: Literal["0.23.0"] = "0.23.0"
    asset_type: AssetType
    packs: tuple[FeaturePack, ...]
    catalog_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FeaturePackCompileRequest(StrictModel):
    asset_type: AssetType
    pack_keys: tuple[str, ...] = ()
    explicit_definition_ids: tuple[str, ...] = ()
    broadcast_context: bool = False


def factor_library_page(
    *,
    asset_type: AssetType | None = None,
    namespace: Namespace | None = None,
    search: str = "",
    offset: int = 0,
    limit: int = 50,
) -> FactorLibraryPage:
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    manifest = build_factor_library_manifest()
    pack_membership: dict[str, list[str]] = defaultdict(list)
    for pack in build_feature_packs():
        for definition_id in pack.ordered_definition_ids:
            pack_membership[definition_id].append(pack.pack_key)
    query = search.strip().casefold()
    definitions = tuple(
        item
        for item in manifest.definitions
        if (namespace is None or item.namespace == namespace)
        and (asset_type is None or asset_type in item.applicable_asset_types)
        and (
            not query
            or query in item.definition_id.casefold()
            or query in item.display_name.casefold()
            or query in item.family_key.casefold()
        )
    )
    items = tuple(
        FactorDefinitionSummary(
            definition_id=item.definition_id,
            display_name=item.display_name,
            namespace=item.namespace,
            family_key=item.family_key,
            applicable_asset_types=item.applicable_asset_types,
            entity_axis=item.entity_axis,
            numeric_contract=item.numeric_contract,
            known_at=item.known_at,
            required_history_sessions=item.history.required_history_sessions,
            research_status=item.status.research_status,
            deployment_status=item.status.deployment_status,
            direction=item.direction,
            pack_keys=tuple(pack_membership[item.definition_id]),
            expression_fingerprint=item.expression_fingerprint,
        )
        for item in definitions[offset : offset + limit]
    )
    return FactorLibraryPage(
        total_count=len(definitions),
        offset=offset,
        limit=limit,
        items=items,
        library_fingerprint=sha256_hexdigest(
            {
                "catalog_version": manifest.catalog_version,
                "definition_ids": tuple(item.definition_id for item in manifest.definitions),
                "expression_fingerprints": tuple(
                    item.expression_fingerprint for item in manifest.definitions
                ),
            }
        ),
    )


def feature_pack_catalog(asset_type: AssetType) -> FeaturePackCatalog:
    packs = tuple(
        pack for pack in build_feature_packs() if asset_type in pack.applicable_asset_types
    )
    return FeaturePackCatalog(
        asset_type=asset_type,
        packs=packs,
        catalog_fingerprint=sha256_hexdigest(
            {
                "asset_type": asset_type,
                "packs": tuple(pack.pack_fingerprint for pack in packs),
            }
        ),
    )


def compile_feature_pack_request(
    request: FeaturePackCompileRequest,
) -> CompiledFeaturePackSelection:
    return compile_feature_pack_selection(
        request.pack_keys,
        asset_type=request.asset_type,
        explicit_definition_ids=request.explicit_definition_ids,
        broadcast_context=request.broadcast_context,
    )
