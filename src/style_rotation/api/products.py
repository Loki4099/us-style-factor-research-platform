"""Public Product representations built only from Product-owned state."""

from __future__ import annotations

from dataclasses import asdict

from style_rotation.api.schemas import (
    ApiContext,
    CurrentProductBacktest,
    CurrentProductCatalogResponse,
    CurrentProductDetailResponse,
    CurrentProductEvidence,
    CurrentProductLifecycleResponse,
    CurrentProductMethod,
    CurrentProductRecommendation,
    CurrentProductRun,
    CurrentProductRunResponse,
    CurrentProductSummary,
    CurrentProductVersion,
    QualitySummary,
)
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.product.management import (
    ProductDetail,
    ProductLifecycleResult,
    ProductSummary,
)
from style_rotation.product.runtime import ProductRecommendationRunResult


def product_catalog_response(
    values: tuple[ProductSummary, ...],
    *,
    context: ApiContext,
) -> CurrentProductCatalogResponse:
    warnings = sorted({code for item in values for code in item.warning_codes})
    return CurrentProductCatalogResponse(
        context=context,
        quality=QualitySummary(
            state="warning" if warnings else "ok",
            codes=warnings,
        ),
        items=[_summary(item) for item in values],
    )


def product_detail_response(
    value: ProductDetail,
    *,
    context: ApiContext,
) -> CurrentProductDetailResponse:
    warnings = list(value.summary.warning_codes)
    return CurrentProductDetailResponse(
        context=context,
        quality=QualitySummary(
            state="warning" if warnings else "ok",
            codes=warnings,
        ),
        summary=_summary(value.summary),
        versions=[CurrentProductVersion(**asdict(item)) for item in value.versions],
        selected_version_id=value.selected_version_id,
        evidence=CurrentProductEvidence(**asdict(value.evidence)),
        method=CurrentProductMethod(**asdict(value.method)),
        backtests=[CurrentProductBacktest(**asdict(item)) for item in value.backtests],
        current_recommendation=(
            None
            if value.current_recommendation is None
            else CurrentProductRecommendation(**asdict(value.current_recommendation))
        ),
        recommendation_history=[
            CurrentProductRecommendation(**asdict(item))
            for item in value.recommendation_history
        ],
        runs=[CurrentProductRun(**asdict(item)) for item in value.runs],
    )


def product_lifecycle_response(
    value: ProductLifecycleResult,
    *,
    context: ApiContext,
) -> CurrentProductLifecycleResponse:
    warnings = list(value.warning_codes)
    return CurrentProductLifecycleResponse(
        context=context,
        quality=QualitySummary(
            state="warning" if warnings else "ok",
            codes=warnings,
        ),
        product_key=value.product_key,
        product_version_id=value.product_version_id,
        lifecycle_state=value.lifecycle_state,
        generation=value.generation,
        warning_codes=warnings,
    )


def product_run_response(
    value: ProductRecommendationRunResult,
    *,
    context: ApiContext,
) -> CurrentProductRunResponse:
    warnings = list(value.warning_codes)
    quality_codes = [*warnings, *([value.failure_code] if value.failure_code else [])]
    return CurrentProductRunResponse(
        context=context,
        quality=QualitySummary(
            state="error" if value.status == "failed" else ("warning" if warnings else "ok"),
            codes=quality_codes,
        ),
        product_key=value.product_key,
        product_version_id=value.product_version_id,
        product_run_id=value.product_run_id,
        decision_session=value.decision_session,
        status=value.status,
        product_recommendation_id=value.product_recommendation_id,
        reused=value.reused,
        warning_codes=warnings,
        failure_code=value.failure_code,
    )


def _summary(value: ProductSummary) -> CurrentProductSummary:
    lane = next((item for item in PRODUCTION_LANES.values()
                 if item.activation_channel == value.production_activation_channel), None)
    return CurrentProductSummary(
        **asdict(value), market_key=None if lane is None else lane.market_key,
        instrument_family=None if lane is None else lane.instrument_family,
    )


__all__ = [
    "product_catalog_response",
    "product_detail_response",
    "product_lifecycle_response",
    "product_run_response",
]
