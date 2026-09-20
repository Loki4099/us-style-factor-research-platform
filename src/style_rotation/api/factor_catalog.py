"""Shared factor-owned catalog for browsing, selection and configuration recovery."""

from fastapi import APIRouter, HTTPException, Query

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.factor_selection_migration import preview_factor_selection_migration
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.contract_types import StrictModel
from style_rotation.factor.catalog_contract import FactorCatalogContract, FactorCatalogEntry
from style_rotation.factor.catalog_details import FactorCatalogDetail, factor_catalog_detail
from style_rotation.factor.catalog_queries import search_catalog
from style_rotation.factor.library_api import FactorDefinitionDetail, factor_definition_detail
from style_rotation.factor.library_catalog import load_factor_registry


class CatalogCapabilities(StrictModel):
    enabled: bool
    version: str
    catalog: FactorCatalogContract | None


class CatalogPage(StrictModel):
    items: tuple[FactorCatalogEntry, ...]
    total_count: int
    offset: int
    limit: int


class CatalogProfile(StrictModel):
    catalog: FactorCatalogDetail
    computation: FactorDefinitionDetail


class CatalogMigration(StrictModel):
    selection: FactorExperimentSelection
    original_fingerprint: str
    factor_mapping: dict[str, str]


def factor_catalog_router() -> APIRouter:
    router = APIRouter(prefix="/api/v2/current/factor-catalog", tags=["factor-current"])

    def required() -> FactorCatalogContract:
        catalog = load_factor_registry().catalog
        if catalog is None:
            raise HTTPException(409, detail="factor_owned_catalog_requires_v026")
        return catalog

    @router.get("/capabilities", response_model=CatalogCapabilities)
    def capabilities() -> CatalogCapabilities:
        registry = load_factor_registry()
        return CatalogCapabilities(
            enabled=registry.catalog is not None,
            version=registry.contract_version,
            catalog=registry.catalog,
        )

    @router.get("", response_model=CatalogPage)
    def page(
        search: str = Query("", max_length=200),
        scope: str | None = None,
        collection: str | None = None,
        category: str | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(40, ge=1, le=200),
    ) -> CatalogPage:
        catalog = required()
        if (
            (scope and scope not in {"asset_technical", "market_technical"})
            or (collection and collection not in catalog.collections)
            or (category and category not in catalog.categories)
        ):
            raise HTTPException(422, detail="unknown_catalog_filter")
        matches = search_catalog(
            catalog, search, scope=scope, collection=collection, category=category
        )
        return CatalogPage(
            items=matches[offset : offset + limit],
            total_count=len(matches),
            offset=offset,
            limit=limit,
        )

    @router.post("/migrate", response_model=CatalogMigration)
    def migrate(selection: FrameworkExperimentSelection) -> CatalogMigration:
        try:
            receipt = preview_factor_selection_migration(selection, required())
        except ValueError as error:
            raise HTTPException(422, detail=str(error)) from error
        return CatalogMigration(
            selection=receipt.selection,
            original_fingerprint=receipt.original_selection_fingerprint,
            factor_mapping=receipt.factor_mapping,
        )

    @router.get("/{factor_id}", response_model=CatalogProfile)
    def profile(factor_id: str) -> CatalogProfile:
        required()
        try:
            detail = factor_catalog_detail(load_factor_registry(), factor_id)
        except LookupError as error:
            raise HTTPException(404, detail="unknown_catalog_factor") from error
        return CatalogProfile(
            catalog=detail, computation=factor_definition_detail(detail.entry.formula_definition_id)
        )

    return router
