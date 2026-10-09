from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Protocol

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from style_rotation.api.actor_context import (
    ActorContext,
    ActorRoleDenied,
    TrustedLocalActorContext,
    require_actor_role,
)
from style_rotation.api.errors import (
    REQUEST_ID_HEADER,
    domain_error_code,
    error_response,
    public_error_code,
    request_id,
    status_error_code,
)
from style_rotation.api.experiment_compilation import (
    experiment_compilation_response,
    experiment_draft_selection,
    experiment_window_choices_response,
)
from style_rotation.api.experiment_evidence import experiment_evidence_archive
from style_rotation.api.experiment_results import experiment_result_response
from style_rotation.api.experiment_tasks import (
    experiment_task_response,
    experiment_task_summary_response,
)
from style_rotation.api.framework_experiments import framework_router
from style_rotation.api.product_timing import product_timing_router
from style_rotation.api.products import (
    product_catalog_response,
    product_detail_response,
    product_lifecycle_response,
    product_run_response,
)
from style_rotation.api.schemas import (
    ApiContext,
    ApiError,
    AssetInformationSource,
    CapabilitiesResponse,
    CurrentAssetInformationResponse,
    CurrentAssetPoolCatalogResponse,
    CurrentAssetPoolSelectableAsset,
    CurrentAssetPoolSelectableCatalogResponse,
    CurrentAssetPoolSummary,
    CurrentExperimentCompilationResponse,
    CurrentExperimentCompileRequest,
    CurrentExperimentResultResponse,
    CurrentExperimentTaskResponse,
    CurrentExperimentTaskSubmitRequest,
    CurrentExperimentTaskSummaryResponse,
    CurrentExperimentWindowChoicesRequest,
    CurrentExperimentWindowChoicesResponse,
    CurrentProductCatalogResponse,
    CurrentProductDetailResponse,
    CurrentProductLifecycleRequest,
    CurrentProductLifecycleResponse,
    CurrentProductMetadataUpdateRequest,
    CurrentProductPromotionRequest,
    CurrentProductPromotionResponse,
    CurrentProductRetirementRequest,
    CurrentProductRunResponse,
    CurrentResearchDefenseMethod,
    CurrentResearchMethodCatalogResponse,
    CurrentResearchMethods,
    CurrentResearchMethodScope,
    CurrentResearchModelMethod,
    CurrentResearchStrategyMethod,
    CurrentResearchStrategyPreset,
    CurrentResearchTimingMethod,
    CurrentRuntimeStatusResponse,
    DomainCapability,
    HealthResponse,
    QualitySummary,
    SessionContextResponse,
)
from style_rotation.architecture import DOMAIN_BOUNDARIES
from style_rotation.catalog.asset_information import AssetInformation, AssetInformationService
from style_rotation.catalog.research_contract_types import StrategyParameterPresetSeed
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.config.current_release import validate_current_release_repository
from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.config.settings import get_settings
from style_rotation.data.asset_pool import AssetPoolProfile, AssetPoolService
from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshCommand,
    ProductionCurrentRefreshError,
)
from style_rotation.experiment.compilation import ExperimentCompilationError, ExperimentCompiler
from style_rotation.experiment.framework_session import FrameworkSessionService
from style_rotation.experiment.market_environment import (
    MarketExecutionEnvironmentError,
    resolve_market_execution_environment,
)
from style_rotation.experiment.run_context import RunContextService
from style_rotation.experiment.runtime import (
    ExperimentRuntime,
    ExperimentRuntimeError,
    ExperimentTaskScheduler,
)
from style_rotation.experiment.session import ExperimentTaskControl
from style_rotation.factor.feature_packs import CompiledFeaturePackSelection
from style_rotation.factor.library_api import (
    FactorClosurePreview,
    FactorClosurePreviewRequest,
    FactorConstructionGraph,
    FactorDefinitionDetail,
    FactorLibraryFacets,
    FactorLibraryPage,
    FactorSelectionResolution,
    FactorSelectionResolveRequest,
    FeaturePackCatalog,
    FeaturePackCompileRequest,
    Namespace,
    OperatorCatalog,
    compile_feature_pack_request,
    factor_closure_preview,
    factor_construction_graph,
    factor_definition_detail,
    factor_library_facets,
    factor_library_page,
    feature_pack_catalog,
    operator_catalog,
    operator_detail,
    resolve_factor_selection,
)
from style_rotation.factor.library_contracts import OperatorSpec
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.persistence.database import database_status_from_engine
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.product.archive import (
    ProductArchiveError,
    ProductArchiveReceipt,
    ProductArchiveService,
)
from style_rotation.product.management import ProductManagementError, ProductManagementService
from style_rotation.product.persistence import ProductDefinitionSeed
from style_rotation.product.promotion import (
    ProductPromotionBoundary,
    ProductPromotionError,
    ProductPromotionRequest,
    ProductPromotionService,
)
from style_rotation.product.rotation_scheduler import ProductTimingScheduler
from style_rotation.product.runtime import (
    ProductRecommendationBoundary,
    ProductRecommendationError,
    ProductRecommendationScheduler,
    ProductRecommendationService,
)
from style_rotation.product.timing import TimingProductError
from style_rotation.product.timing_service import ProductTimingService
from style_rotation.runtime.current_state import ConfiguredCurrentRuntimeState, CurrentRuntimeState
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.signal.views import (
    CompiledSignalView,
    SignalViewCompileRequest,
    compile_signal_view,
)

DEFAULT_STATIC_DIR = Path(__file__).parents[3] / "frontend" / "dist"
LOGGER = logging.getLogger(__name__)
INTERFACE_STATES = (
    "loading",
    "empty",
    "partial",
    "warning",
    "error",
    "stale",
    "invalidated",
)


class DatabaseRevisionReader(Protocol):
    def database_revision(self) -> str | None: ...


class AssetInformationReader(Protocol):
    def get(self, security_sid: uuid.UUID) -> AssetInformation: ...


class _CurrentDatabaseReader:
    def __init__(self, engine: Engine, database_url: str) -> None:
        self._engine = engine
        self._database_url = database_url

    def database_revision(self) -> str | None:
        return database_status_from_engine(self._engine, self._database_url).current_revision


def _resolve_root(project_root: Path, configured: str) -> Path:
    candidate = Path(configured)
    return (candidate if candidate.is_absolute() else project_root / candidate).resolve()


def _public_strategy_preset(
    item: StrategyParameterPresetSeed,
) -> CurrentResearchStrategyPreset:
    target_k = item.parameters.get("target_k")
    if isinstance(target_k, bool) or not isinstance(target_k, int) or target_k < 1:
        raise ValueError("Research Strategy preset has an invalid target_k")
    return CurrentResearchStrategyPreset(
        strategy_variant_key=item.strategy_variant_key,
        preset_key=item.preset_key,
        name=item.name,
        description=item.description,
        target_k=target_k,
    )


@dataclass(frozen=True, slots=True)
class _ProductionRuntime:
    asset_pools: AssetPoolService
    tasks: ExperimentTaskControl
    compiler: ExperimentCompiler
    run_contexts: RunContextService
    factors: FactorMaterializationService
    signals: SignalMaterializationService
    framework_sessions: FrameworkSessionService


def _production_runtime(
    engine: Engine,
    *,
    project_root: Path,
    factors: FactorMaterializationService | None = None,
    unified_inputs: bool = False,
) -> _ProductionRuntime:
    from style_rotation.experiment.timing_compilation import ExperimentTimingResolver

    settings = get_settings()
    data_root = _resolve_root(project_root, settings.data_root)
    factor_root = _resolve_root(project_root, settings.factor_cache_directory)
    signal_root = _resolve_root(project_root, settings.signal_cache_directory)
    factor_root.mkdir(parents=True, exist_ok=True)
    signal_root.mkdir(parents=True, exist_ok=True)

    unified_assets = None
    if unified_inputs:
        from style_rotation.data.unified import UnifiedAssetData

        unified_assets = UnifiedAssetData(engine, data_root)
        unified_assets._candidate()
    asset_pools = AssetPoolService(engine)
    run_contexts = RunContextService.from_asset_pool_service(
        asset_pools,
        project_root=project_root,
        data_root=data_root,
        maximum_cached_input_bundles=settings.experiment_input_cache_maximum_bundles,
        unified_assets=unified_assets,
    )
    factors = factors or FactorMaterializationService.from_engine(engine, factor_root=factor_root)
    signals = SignalMaterializationService(cache_root=signal_root)
    runtime = ExperimentRuntime(
        run_contexts=run_contexts,
        factors=factors,
        signals=signals,
    )
    tasks = ExperimentTaskControl(
        ExperimentTaskScheduler(
            runtime,
            maximum_concurrent_tasks=settings.experiment_maximum_concurrent_tasks,
            maximum_attempts=settings.experiment_maximum_attempts,
        )
    )
    return _ProductionRuntime(
        asset_pools=asset_pools,
        tasks=tasks,
        compiler=ExperimentCompiler(
            asset_pools,
            tasks,
            data_root=data_root,
            timing_resolver=ExperimentTimingResolver(asset_pools, run_contexts, factors, data_root),
        ),
        run_contexts=run_contexts,
        factors=factors,
        signals=signals,
        framework_sessions=FrameworkSessionService(
            asset_pools,
            run_contexts,
            factors,
            signals,
            data_root=data_root,
            execution_lane=tasks.execution_lane,
            maximum_attempts=settings.experiment_maximum_attempts,
            unified_inputs=unified_inputs,
        ),
    )


def create_app(
    reader: DatabaseRevisionReader | None = None,
    *,
    static_directory: Path | None = None,
    current_runtime_state: CurrentRuntimeState | None = None,
    actor_context: ActorContext | None = None,
    asset_pools: AssetPoolService | None = None,
    asset_information: AssetInformationReader | None = None,
    experiment_tasks: ExperimentTaskControl | None = None,
    experiment_compiler: ExperimentCompiler | None = None,
    framework_sessions: FrameworkSessionService | None = None,
    product_promotions: ProductPromotionBoundary | None = None,
    product_management: ProductManagementService | None = None,
    product_recommendations: ProductRecommendationBoundary | None = None,
    product_timing: ProductTimingService | None = None,
    enable_product_timing_scheduler: bool = False,
) -> FastAPI:
    """Build the active application or an explicitly injected test composition."""
    if enable_product_timing_scheduler and product_timing is None:
        raise ValueError("timing_scheduler_requires_an_explicit_service")
    if reader is None:
        from style_rotation.config.current_release import current_release_manifest

        if current_release_manifest().system_version in {"0.25.0", "0.26.0", "0.30.0"}:
            from style_rotation.runtime.application import compose_active

            return compose_active()

    project_root = Path(__file__).resolve().parents[3]
    production_bootstrap = reader is None
    application_engine: Engine | None = None
    settings = get_settings()
    product_scheduler: ProductRecommendationScheduler | None = None
    runtime_release = runtime_contract_release()
    if production_bootstrap:
        if runtime_release.manifest.governance.freeze_status == "candidate_not_active":
            raise ValueError("candidate_api_requires_explicit_isolated_composition")
        validate_current_release_repository(project_root)
        application_engine = create_postgres_engine(settings.database_url)
        reader = _CurrentDatabaseReader(application_engine, settings.database_url)
        production = _production_runtime(
            application_engine,
            project_root=project_root,
        )
        asset_pools = production.asset_pools
        asset_information = AssetInformationService(application_engine)
        experiment_tasks = production.tasks
        experiment_compiler = production.compiler
        framework_sessions = production.framework_sessions
        product_root = _resolve_root(project_root, settings.data_root) / "product-evidence"
        product_promotions = ProductPromotionService(
            application_engine,
            product_root=product_root,
        )
        product_management = ProductManagementService(
            application_engine,
            product_root=product_root,
        )
        recommendation_service_instance = ProductRecommendationService(
            application_engine,
            compiler=production.compiler,
            framework_sessions=production.framework_sessions,
            run_contexts=production.run_contexts,
            factors=production.factors,
            signals=production.signals,
            product_root=product_root,
            production_refresh=ProductionCurrentRefreshCommand(
                project_root=project_root,
                database_url=settings.database_url,
                object_root=_resolve_root(project_root, settings.data_root) / "production-current",
                timeout_seconds=settings.product_data_refresh_timeout_seconds,
            ),
        )
        product_recommendations = recommendation_service_instance
        product_scheduler = ProductRecommendationScheduler(
            recommendation_service_instance,
            poll_seconds=settings.product_scheduler_poll_seconds,
        )
        current_runtime_state = ConfiguredCurrentRuntimeState(
            mode="maintenance_read_only" if settings.maintenance_read_only else "active"
        )
    elif current_runtime_state is None:
        current_runtime_state = ConfiguredCurrentRuntimeState(mode="active")
    if actor_context is None:
        actor_context = TrustedLocalActorContext(
            actor_key=settings.api_actor_key,
            operator_enabled=settings.api_operator_enabled,
        )
    if reader is None or current_runtime_state is None or actor_context is None:
        raise RuntimeError("v0.24_api_composition_is_incomplete")

    def context() -> ApiContext:
        return ApiContext(
            system_version=runtime_release.manifest.contract_version,
            read_only=current_runtime_state.current().read_only,
        )

    def require_research_mutation() -> None:
        if not current_runtime_state.current().research_editing_allowed:
            raise HTTPException(
                status_code=423,
                detail="current_runtime_maintenance_read_only",
            )

    def require_product_mutation() -> None:
        if not current_runtime_state.current().product_operations_allowed:
            raise HTTPException(
                status_code=423,
                detail="current_runtime_maintenance_read_only",
            )

    def task_control() -> ExperimentTaskControl:
        if experiment_tasks is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "experiment_task_runtime_unavailable"},
            )
        return experiment_tasks

    def compilation_service() -> ExperimentCompiler:
        if experiment_compiler is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "experiment_compiler_unavailable"},
            )
        return experiment_compiler

    def promotion_service() -> ProductPromotionBoundary:
        if product_promotions is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "product_promotion_runtime_unavailable"},
            )
        return product_promotions

    def management_service() -> ProductManagementService:
        if product_management is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "product_management_runtime_unavailable"},
            )
        return product_management

    def recommendation_service() -> ProductRecommendationBoundary:
        if product_recommendations is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "product_recommendation_runtime_unavailable"},
            )
        return product_recommendations

    timing_scheduler = (
        ProductTimingScheduler(product_timing, require_write=require_product_mutation)
        if enable_product_timing_scheduler and product_timing is not None
        else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if product_scheduler is not None:
            product_scheduler.start()
        if timing_scheduler is not None:
            timing_scheduler.start()
        try:
            yield
        finally:
            if timing_scheduler is not None:
                timing_scheduler.close()
            if product_scheduler is not None:
                product_scheduler.close()
            if experiment_tasks is not None:
                experiment_tasks.close()
            if application_engine is not None:
                application_engine.dispose()

    app = FastAPI(
        title=f"{runtime_release.manifest.release_key} Research API",
        version=runtime_release.manifest.contract_version,
        description=(
            "The sole Asset Pool, Factor, Research Method, ephemeral "
            "Experiment and Product promotion interface."
        ),
        docs_url="/api/v2/docs",
        redoc_url=None,
        openapi_url="/api/v2/openapi.json",
        lifespan=lifespan,
        responses={
            400: {"model": ApiError, "description": "Invalid request"},
            403: {"model": ApiError, "description": "Forbidden"},
            404: {"model": ApiError, "description": "Not found"},
            409: {"model": ApiError, "description": "Conflict"},
            422: {"model": ApiError, "description": "Validation failed"},
            423: {"model": ApiError, "description": "Maintenance read-only"},
            500: {"model": ApiError, "description": "Internal server error"},
            503: {"model": ApiError, "description": "Service unavailable"},
        },
    )
    from style_rotation.api.factor_catalog import factor_catalog_router

    app.include_router(factor_catalog_router())
    app.include_router(
        framework_router(
            framework_sessions,
            actor=lambda: require_actor_role(actor_context, required_role="researcher"),
            mutation=require_research_mutation,
            promotions=product_promotions
            if isinstance(product_promotions, ProductPromotionService)
            else None,
            product_mutation=require_product_mutation,
        )
    )
    app.state.framework_sessions = framework_sessions
    app.state.asset_pools = asset_pools
    app.state.asset_information = asset_information
    app.state.experiment_tasks = experiment_tasks
    app.state.experiment_compiler = experiment_compiler
    app.state.product_promotions = product_promotions
    app.state.product_management = product_management
    app.state.product_recommendations = product_recommendations

    @app.middleware("http")
    async def correlate_request(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request.state.request_id = uuid.uuid4().hex
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id(request)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        issues = [
            {
                "location": ".".join(str(part) for part in item.get("loc", ())),
                "type": str(item.get("type", "validation_error")),
            }
            for item in error.errors()
        ]
        return error_response(
            request,
            status_code=422,
            code="invalid_request",
            details={"issues": issues},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        detail = error.detail
        fallback = status_error_code(error.status_code)
        if isinstance(detail, dict):
            code = public_error_code(detail.get("code"), fallback=fallback)
        else:
            code = fallback
        return error_response(
            request,
            status_code=error.status_code,
            code=code,
            headers=error.headers,
        )

    @app.exception_handler(LookupError)
    async def lookup_error(request: Request, _error: LookupError) -> JSONResponse:
        return error_response(
            request,
            status_code=404,
            code="not_found",
        )

    @app.exception_handler(ActorRoleDenied)
    async def actor_role_denied(request: Request, error: ActorRoleDenied) -> JSONResponse:
        return error_response(
            request,
            status_code=403,
            code="actor_role_denied",
            details={"required_role": error.required_role},
        )

    @app.exception_handler(ExperimentRuntimeError)
    async def experiment_runtime_error(
        request: Request, error: ExperimentRuntimeError
    ) -> JSONResponse:
        return error_response(
            request,
            status_code=409,
            code=domain_error_code(error, fallback="experiment_runtime_conflict"),
            message_key="experiment_runtime_conflict",
        )

    @app.exception_handler(ExperimentCompilationError)
    async def experiment_compilation_error(
        request: Request, error: ExperimentCompilationError
    ) -> JSONResponse:
        stale = str(error) == "experiment_window_choice_is_invalid_or_stale"
        return error_response(
            request,
            status_code=409 if stale else 422,
            code=(
                "experiment_window_choice_stale"
                if stale
                else domain_error_code(error, fallback="experiment_draft_invalid")
            ),
            message_key=("experiment_window_choice_stale" if stale else "experiment_draft_invalid"),
        )

    @app.exception_handler(ProductPromotionError)
    async def product_promotion_error(
        request: Request, error: ProductPromotionError
    ) -> JSONResponse:
        conflict = str(error) in {
            "product_promotion_definition_identity_conflict",
            "product_promotion_definition_display_metadata_differs",
            "product_promotion_existing_version_identity_differs",
            "product_promotion_existing_database_evidence_differs",
            "product_promotion_existing_evidence_identity_differs",
            "product_promotion_existing_evidence_semantics_differ",
        }
        return error_response(
            request,
            status_code=409 if conflict else 422,
            code=domain_error_code(error, fallback="product_promotion_invalid"),
            message_key="conflict" if conflict else "invalid_request",
        )

    @app.exception_handler(ProductManagementError)
    async def product_management_error(
        request: Request, error: ProductManagementError
    ) -> JSONResponse:
        code = domain_error_code(error, fallback="product_management_invalid")
        status = 404 if code in {"product_not_found", "product_version_not_found"} else 409
        return error_response(
            request,
            status_code=status,
            code=code,
            message_key="not_found" if status == 404 else "conflict",
        )

    @app.exception_handler(ProductionCurrentRefreshError)
    async def production_refresh_error(
        request: Request, error: ProductionCurrentRefreshError
    ) -> JSONResponse:
        return error_response(
            request,
            status_code=503,
            code=domain_error_code(error, fallback="production_refresh_unavailable"),
            message_key="conflict",
        )

    @app.exception_handler(ProductRecommendationError)
    async def product_recommendation_error(
        request: Request, error: ProductRecommendationError
    ) -> JSONResponse:
        return error_response(
            request,
            status_code=409,
            code=domain_error_code(error, fallback="product_recommendation_conflict"),
            message_key="conflict",
        )

    @app.exception_handler(TimingProductError)
    async def product_timing_error(request: Request, error: TimingProductError) -> JSONResponse:
        return error_response(
            request,
            status_code=409,
            code=domain_error_code(error, fallback="product_timing_conflict"),
            message_key="conflict",
        )

    @app.exception_handler(ProductArchiveError)
    async def product_archive_error(request: Request, error: ProductArchiveError) -> JSONResponse:
        LOGGER.warning("Product archive rejected request_id=%s: %s", request_id(request), error)
        return error_response(
            request,
            status_code=409,
            code="product_" + str(error).partition(":")[0],
            message_key="conflict",
        )

    @app.exception_handler(ValueError)
    async def value_error(request: Request, _error: ValueError) -> JSONResponse:
        LOGGER.warning("Invalid request request_id=%s", request_id(request), exc_info=_error)
        return error_response(
            request,
            status_code=422,
            code="invalid_request",
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        LOGGER.exception("Unhandled API error request_id=%s", request_id(request), exc_info=error)
        return error_response(
            request,
            status_code=500,
            code="internal_error",
        )

    @app.get("/api/v2/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            database_revision=reader.database_revision(),
        )

    @app.get(
        "/api/v2/runtime-status",
        response_model=CurrentRuntimeStatusResponse,
        tags=["system"],
    )
    def runtime_status() -> CurrentRuntimeStatusResponse:
        status = current_runtime_state.current()
        return CurrentRuntimeStatusResponse(
            context=context(),
            quality=QualitySummary(
                state="warning" if status.reason_codes else "ok",
                codes=list(status.reason_codes),
            ),
            mode=status.mode,
            research_editing_allowed=status.research_editing_allowed,
            product_operations_allowed=status.product_operations_allowed,
            maintenance_read_only=status.maintenance_read_only,
            reason_codes=list(status.reason_codes),
        )

    @app.get("/api/v2/session", response_model=SessionContextResponse, tags=["system"])
    def session_context() -> SessionContextResponse:
        actor = actor_context.current()
        return SessionContextResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            actor_key=actor.actor_key,
            roles=sorted(actor.roles),
            authentication_source=actor.authentication_source,
        )

    @app.get("/api/v2/capabilities", response_model=CapabilitiesResponse, tags=["system"])
    def capabilities() -> CapabilitiesResponse:
        available = {
            "catalog",
            "data",
            "factor",
            "signal",
            "model",
            "strategy",
            "experiment",
            "product",
        }
        return CapabilitiesResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            domains=[
                DomainCapability(
                    key=item.key,
                    purpose=item.purpose,
                    upstream=list(item.upstream),
                    delivery_milestone=item.delivery_milestone,
                    availability="available" if item.key in available else "planned",
                )
                for item in DOMAIN_BOUNDARIES
            ],
            endpoints=[
                "health",
                "runtime_status",
                "session",
                "asset_pools",
                "asset_information",
                "factor_library",
                "research_methods",
                "experiment_compilation",
                "experiment_tasks",
                "experiment_results",
                "product_promotions",
                "product_management",
                "product_recommendations",
            ],
            interface_states=list(INTERFACE_STATES),
            languages=["zh-CN", "en"],
        )

    @app.get(
        "/api/v2/current/asset-pools",
        response_model=CurrentAssetPoolCatalogResponse,
        tags=["asset-pool-current"],
    )
    def current_asset_pools(
        profile: Annotated[AssetPoolProfile, Query()] = "research_backtest",
    ) -> CurrentAssetPoolCatalogResponse:
        if asset_pools is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "asset_pool_catalog_unavailable"},
            )
        items = asset_pools.list_active(profile=profile)
        return CurrentAssetPoolCatalogResponse(
            context=context(),
            quality=QualitySummary(
                state="ok" if items else "warning",
                codes=[] if items else ["asset_pool.empty"],
            ),
            items=[
                CurrentAssetPoolSummary.model_validate(item, from_attributes=True) for item in items
            ],
        )

    @app.get(
        "/api/v2/current/asset-pools/{activation_channel}/assets",
        response_model=CurrentAssetPoolSelectableCatalogResponse,
        tags=["asset-pool-current"],
    )
    def current_asset_pool_assets(
        activation_channel: str,
        profile: Annotated[AssetPoolProfile, Query()] = "research_backtest",
    ) -> CurrentAssetPoolSelectableCatalogResponse:
        if asset_pools is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "asset_pool_catalog_unavailable"},
            )
        if getattr(getattr(app.state, "framework_sessions", None), "unified_inputs", False) is True:
            from style_rotation.data.manual_selection import selectable_catalog

            catalog = selectable_catalog(
                app.state.framework_sessions.contexts._unified_assets,
                asset_pools.resolve(profile=profile, activation_channel=activation_channel),
            )
        else:
            catalog = asset_pools.list_selectable_assets(
                profile=profile,
                activation_channel=activation_channel,
            )
        return CurrentAssetPoolSelectableCatalogResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            asset_pool_revision_id=catalog.asset_pool_revision_id,
            activation_channel=catalog.activation_channel,
            release_fingerprint=catalog.release_fingerprint,
            items=[
                CurrentAssetPoolSelectableAsset.model_validate(item, from_attributes=True)
                for item in catalog.items
            ],
        )

    @app.get(
        "/api/v2/current/asset-pools/{activation_channel}/assets/{security_sid}/information",
        response_model=CurrentAssetInformationResponse,
        tags=["asset-information-current"],
    )
    def current_asset_information(
        activation_channel: str,
        security_sid: uuid.UUID,
        profile: Annotated[AssetPoolProfile, Query()] = "research_backtest",
    ) -> CurrentAssetInformationResponse:
        if asset_pools is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "asset_pool_catalog_unavailable"},
            )
        if asset_information is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "asset_information_unavailable"},
            )
        if getattr(getattr(app.state, "framework_sessions", None), "unified_inputs", False) is True:
            from style_rotation.data.manual_selection import selectable_catalog

            catalog = selectable_catalog(
                app.state.framework_sessions.contexts._unified_assets,
                asset_pools.resolve(profile=profile, activation_channel=activation_channel),
            )
        else:
            catalog = asset_pools.list_selectable_assets(
                profile=profile,
                activation_channel=activation_channel,
            )
        selected = next(
            (item for item in catalog.items if item.security_sid == security_sid),
            None,
        )
        if selected is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "asset_information_not_in_pool"},
            )
        information = asset_information.get(security_sid)
        identity_only = information.information_quality == "identity_only"
        return CurrentAssetInformationResponse(
            context=context(),
            quality=QualitySummary(
                state="partial" if identity_only else "ok",
                codes=["asset_information.identity_only"] if identity_only else [],
            ),
            security_sid=selected.security_sid,
            security_key=selected.security_key,
            symbol=selected.symbol,
            name=selected.name,
            market_key=selected.market_key,
            instrument_family=selected.instrument_family,
            venue_mic=selected.venue_mic,
            currency=selected.currency,
            calendar_key=selected.calendar_key,
            available_from=selected.available_from,
            available_to=selected.available_to,
            currently_available=selected.currently_available,
            information_version=information.information_version,
            information_quality=information.information_quality,
            summary_zh=information.summary_zh,
            summary_en=information.summary_en,
            research_notes_zh=information.research_notes_zh,
            research_notes_en=information.research_notes_en,
            classification=information.classification_document,
            sources=[
                AssetInformationSource.model_validate(item) for item in information.source_document
            ],
            information_fingerprint=information.information_fingerprint,
            updated_at=information.updated_at,
        )

    @app.get(
        "/api/v2/current/research-methods",
        response_model=CurrentResearchMethodCatalogResponse,
        tags=["research-method-current"],
    )
    def current_research_methods(
        activation_channel: Annotated[str, Query(min_length=1, max_length=200)],
    ) -> CurrentResearchMethodCatalogResponse:
        if asset_pools is None:
            raise HTTPException(
                status_code=503,
                detail={"code": "asset_pool_catalog_unavailable"},
            )
        try:
            pool = asset_pools.resolve(
                profile="research_backtest",
                activation_channel=activation_channel,
            )
            runtime_scope = pool.runtime_scope()
            environment = resolve_market_execution_environment(runtime_scope)
        except (LookupError, ValueError, MarketExecutionEnvironmentError) as error:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "research_method_scope_is_invalid",
                    "reason": str(error),
                },
            ) from error
        market_key = runtime_scope.market_keys[0]
        instrument_family = runtime_scope.instrument_families[0]
        currency = runtime_scope.currencies[0]
        methods = current_research_method_registry()
        strategies = tuple(
            item
            for item in methods.strategies
            if instrument_family in item.applicable_instrument_families
        )
        strategy_keys = {item.variant_key for item in strategies}
        defenses = tuple(
            item
            for item in methods.defenses
            if market_key in item.applicable_market_keys
            and instrument_family in item.applicable_instrument_families
            and pool.universe_key in item.required_universe_keys
        )
        return CurrentResearchMethodCatalogResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            scope=CurrentResearchMethodScope(
                asset_pool_revision_id=pool.asset_pool_revision_id,
                activation_channel=pool.activation_channel,
                release_fingerprint=pool.release_fingerprint,
                universe_key=pool.universe_key,
                market_key=market_key,
                instrument_family=instrument_family,
                currency=currency,
                calendar_keys=list(runtime_scope.calendar_keys),
                market_execution_environment_key=environment.environment_key,
            ),
            methods=CurrentResearchMethods(
                timing_methods=[
                    CurrentResearchTimingMethod(method_key=m.method_key, name=m.name)
                    for m in methods.market_timing_methods
                ],
                models=[
                    CurrentResearchModelMethod.model_validate(item, from_attributes=True)
                    for item in methods.models
                ],
                strategies=[
                    CurrentResearchStrategyMethod.model_validate(item, from_attributes=True)
                    for item in strategies
                ],
                strategy_presets=[
                    _public_strategy_preset(item)
                    for item in methods.strategy_presets
                    if item.strategy_variant_key in strategy_keys
                ],
                defenses=[
                    CurrentResearchDefenseMethod.model_validate(item, from_attributes=True)
                    for item in defenses
                ],
            ),
        )

    @app.get(
        "/api/v2/current/factor-library",
        response_model=FactorLibraryPage,
        tags=["factor-current"],
    )
    def current_factor_library(
        asset_type: Annotated[Literal["stock", "adr", "etf", "etp"] | None, Query()] = None,
        namespace: Annotated[Namespace | None, Query()] = None,
        scope: Annotated[Literal["asset", "context"], Query()] = "asset",
        search: Annotated[str, Query(max_length=200)] = "",
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> FactorLibraryPage:
        return factor_library_page(
            asset_type=asset_type,
            namespace=namespace,
            scope=scope,
            search=search,
            offset=offset,
            limit=limit,
        )

    @app.get(
        "/api/v2/current/factor-library/facets",
        response_model=FactorLibraryFacets,
        tags=["factor-current"],
    )
    def current_factor_facets(
        asset_type: Annotated[Literal["stock", "adr", "etf", "etp"] | None, Query()] = None,
    ) -> FactorLibraryFacets:
        return factor_library_facets(asset_type=asset_type)

    @app.post(
        "/api/v2/current/factor-selections/resolve",
        response_model=FactorSelectionResolution,
        tags=["factor-current"],
    )
    def current_factor_selection(
        request: FactorSelectionResolveRequest,
    ) -> FactorSelectionResolution:
        return resolve_factor_selection(request)

    @app.get(
        "/api/v2/current/factor-library/{definition_id}",
        response_model=FactorDefinitionDetail,
        tags=["factor-current"],
    )
    def current_factor_detail(definition_id: str) -> FactorDefinitionDetail:
        return factor_definition_detail(definition_id)

    @app.get(
        "/api/v2/current/factor-library/{definition_id}/construction",
        response_model=FactorConstructionGraph,
        tags=["factor-current"],
    )
    def current_factor_construction(definition_id: str) -> FactorConstructionGraph:
        return factor_construction_graph(definition_id)

    @app.get(
        "/api/v2/current/operators",
        response_model=OperatorCatalog,
        tags=["factor-current"],
    )
    def current_operators() -> OperatorCatalog:
        return operator_catalog()

    @app.get(
        "/api/v2/current/operators/{operator_key}",
        response_model=OperatorSpec,
        tags=["factor-current"],
    )
    def current_operator_detail(operator_key: str) -> OperatorSpec:
        return operator_detail(operator_key)

    @app.get(
        "/api/v2/current/feature-packs",
        response_model=FeaturePackCatalog,
        tags=["factor-current"],
    )
    def current_feature_packs(
        asset_type: Literal["stock", "adr", "etf", "etp"],
    ) -> FeaturePackCatalog:
        return feature_pack_catalog(asset_type)

    @app.post(
        "/api/v2/current/feature-packs/compile-preview",
        response_model=CompiledFeaturePackSelection,
        tags=["factor-current"],
    )
    def current_compile_feature_packs(
        request: FeaturePackCompileRequest,
    ) -> CompiledFeaturePackSelection:
        return compile_feature_pack_request(request)

    @app.post(
        "/api/v2/current/factor-selections/closure-preview",
        response_model=FactorClosurePreview,
        tags=["factor-current"],
    )
    def current_factor_closure_preview(
        request: FactorClosurePreviewRequest,
    ) -> FactorClosurePreview:
        return factor_closure_preview(request)

    @app.post(
        "/api/v2/current/signal-views/compile-preview",
        response_model=CompiledSignalView,
        tags=["signal-current"],
    )
    def current_compile_signal_view(request: SignalViewCompileRequest) -> CompiledSignalView:
        return compile_signal_view(request)

    @app.post(
        "/api/v2/current/experiment-window-choices",
        response_model=CurrentExperimentWindowChoicesResponse,
        tags=["experiment-current"],
    )
    def current_experiment_window_choices(
        request: CurrentExperimentWindowChoicesRequest,
    ) -> CurrentExperimentWindowChoicesResponse:
        require_actor_role(actor_context, required_role="researcher")
        choices = compilation_service().window_choices(experiment_draft_selection(request.draft))
        return experiment_window_choices_response(choices, context=context())

    @app.post(
        "/api/v2/current/experiment-compilations",
        response_model=CurrentExperimentCompilationResponse,
        status_code=201,
        tags=["experiment-current"],
    )
    def compile_current_experiment(
        request: CurrentExperimentCompileRequest,
    ) -> CurrentExperimentCompilationResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        require_research_mutation()
        compiled = compilation_service().compile(
            experiment_draft_selection(request.draft),
            window_choice_id=request.window_choice_id,
            actor_key=actor_key,
        )
        return experiment_compilation_response(compiled, context=context())

    @app.post(
        "/api/v2/current/experiment-tasks",
        response_model=CurrentExperimentTaskSummaryResponse,
        status_code=202,
        tags=["experiment-current"],
    )
    def submit_current_experiment_task(
        request: CurrentExperimentTaskSubmitRequest,
    ) -> CurrentExperimentTaskSummaryResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        require_research_mutation()
        snapshot = task_control().submit(
            request.compiled_experiment_id,
            actor_key=actor_key,
            idempotency_key=request.idempotency_key,
        )
        return experiment_task_summary_response(snapshot, context=context())

    @app.get(
        "/api/v2/current/experiment-tasks/{task_id}",
        response_model=CurrentExperimentTaskSummaryResponse,
        responses={
            200: {
                "headers": {
                    "ETag": {
                        "description": "Revision identity for conditional polling.",
                        "schema": {"type": "string"},
                    }
                }
            },
            304: {
                "description": "The task revision has not changed.",
                "headers": {
                    "ETag": {
                        "description": "The unchanged task revision identity.",
                        "schema": {"type": "string"},
                    }
                },
            },
        },
        tags=["experiment-current"],
    )
    def current_experiment_task_status(
        task_id: uuid.UUID,
        request: Request,
    ) -> CurrentExperimentTaskSummaryResponse | Response:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        snapshot = task_control().get(task_id, actor_key=actor_key)
        etag = f'"revision-{snapshot.revision}"'
        if request.headers.get("if-none-match") == etag:
            return Response(
                status_code=304,
                headers={"ETag": etag, "Cache-Control": "private, no-cache"},
            )
        response = experiment_task_summary_response(snapshot, context=context())
        return JSONResponse(
            content=response.model_dump(mode="json"),
            headers={"ETag": etag, "Cache-Control": "private, no-cache"},
        )

    @app.get(
        "/api/v2/current/experiment-tasks/{task_id}/detail",
        response_model=CurrentExperimentTaskResponse,
        tags=["experiment-current"],
    )
    def current_experiment_task_detail(task_id: uuid.UUID) -> CurrentExperimentTaskResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        return experiment_task_response(
            task_control().get(task_id, actor_key=actor_key),
            context=context(),
        )

    @app.get(
        "/api/v2/current/experiment-tasks/{task_id}/result",
        response_model=CurrentExperimentResultResponse,
        tags=["experiment-current"],
    )
    def current_experiment_task_result(
        task_id: uuid.UUID,
        max_points: Annotated[int, Query(ge=2, le=2000)] = 600,
    ) -> CurrentExperimentResultResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        return experiment_result_response(
            task_control().get(task_id, actor_key=actor_key),
            context=context(),
            max_points=max_points,
        )

    @app.get(
        "/api/v2/current/experiment-tasks/{task_id}/evidence",
        response_class=Response,
        responses={
            200: {
                "content": {"application/zip": {}},
                "description": "Complete immutable experiment evidence archive.",
            }
        },
        tags=["experiment-current"],
    )
    def current_experiment_task_evidence(task_id: uuid.UUID) -> Response:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        archive, manifest_fingerprint = experiment_evidence_archive(
            task_control().get(task_id, actor_key=actor_key)
        )
        archive_sha256 = hashlib.sha256(archive).hexdigest()
        return Response(
            content=archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="experiment-{task_id}-evidence.zip"'
                ),
                "X-Evidence-Manifest-SHA256": manifest_fingerprint,
                "X-Archive-SHA256": archive_sha256,
                "Cache-Control": "private, no-store",
            },
        )

    @app.post(
        "/api/v2/current/experiment-tasks/{task_id}/promote-product",
        response_model=CurrentProductPromotionResponse,
        status_code=201,
        tags=["product-current"],
    )
    def promote_current_experiment_to_product(
        task_id: uuid.UUID,
        request: CurrentProductPromotionRequest,
    ) -> CurrentProductPromotionResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        require_product_mutation()
        promoted = promotion_service().promote(
            task_control().get(task_id, actor_key=actor_key),
            ProductPromotionRequest(
                definition=ProductDefinitionSeed(
                    product_key=request.product_key,
                    display_name=request.display_name,
                    description=request.description,
                ),
                source_experiment_run_id=request.source_experiment_run_id,
                user_confirmation=request.user_confirmation,
            ),
        )
        warning_codes = list(promoted.warning_codes)
        return CurrentProductPromotionResponse(
            context=context(),
            quality=QualitySummary(
                state="warning" if warning_codes else "ok",
                codes=warning_codes,
            ),
            product_definition_id=promoted.product_definition_id,
            product_version_id=promoted.product_version_id,
            product_research_evidence_id=(promoted.product_research_evidence_id),
            product_key=promoted.product_key,
            version_number=promoted.version_number,
            product_version_fingerprint=promoted.product_version_fingerprint,
            evidence_fingerprint=promoted.evidence_fingerprint,
            warning_codes=warning_codes,
            reused=promoted.reused,
        )

    @app.get(
        "/api/v2/current/products",
        response_model=CurrentProductCatalogResponse,
        tags=["product-current"],
    )
    def current_products() -> CurrentProductCatalogResponse:
        require_actor_role(actor_context, required_role="researcher")
        return product_catalog_response(management_service().list(), context=context())

    @app.get(
        "/api/v2/current/products/{product_key}",
        response_model=CurrentProductDetailResponse,
        tags=["product-current"],
    )
    def current_product_detail(
        product_key: str,
        product_version_id: Annotated[uuid.UUID | None, Query()] = None,
        max_points: Annotated[int, Query(ge=2, le=2000)] = 600,
    ) -> CurrentProductDetailResponse:
        require_actor_role(actor_context, required_role="researcher")
        return product_detail_response(
            management_service().get(
                product_key,
                product_version_id=product_version_id,
                max_points=max_points,
            ),
            context=context(),
        )

    @app.patch(
        "/api/v2/current/products/{product_key}",
        response_model=CurrentProductDetailResponse,
        tags=["product-current"],
    )
    def update_current_product(
        product_key: str,
        request: CurrentProductMetadataUpdateRequest,
    ) -> CurrentProductDetailResponse:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        service = management_service()
        service.update_metadata(
            product_key,
            ProductDefinitionSeed(
                product_key=product_key,
                display_name=request.display_name,
                description=request.description,
            ),
        )
        return product_detail_response(service.get(product_key), context=context())

    @app.post(
        "/api/v2/current/products/{product_key}/activate",
        response_model=CurrentProductLifecycleResponse,
        tags=["product-current"],
    )
    def activate_current_product(
        product_key: str,
        request: CurrentProductLifecycleRequest,
    ) -> CurrentProductLifecycleResponse:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        service = management_service()
        version_id = request.product_version_id
        if version_id is None:
            version_id = service.get(product_key).versions[0].product_version_id
        return product_lifecycle_response(
            service.activate(
                product_key,
                product_version_id=version_id,
                expected_generation=request.expected_generation,
            ),
            context=context(),
        )

    @app.post(
        "/api/v2/current/products/{product_key}/suspend",
        response_model=CurrentProductLifecycleResponse,
        tags=["product-current"],
    )
    def suspend_current_product(
        product_key: str,
        request: CurrentProductLifecycleRequest,
    ) -> CurrentProductLifecycleResponse:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        service = management_service()
        current = service.get(product_key).summary.active_product_version_id
        if request.product_version_id is not None and request.product_version_id != current:
            raise ProductManagementError("product_version_is_not_deployed")
        return product_lifecycle_response(
            service.suspend(
                product_key,
                expected_generation=request.expected_generation,
            ),
            context=context(),
        )

    @app.post(
        "/api/v2/current/products/{product_key}/run",
        response_model=CurrentProductRunResponse,
        tags=["product-current"],
    )
    def run_current_product(product_key: str) -> CurrentProductRunResponse:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        return product_run_response(
            recommendation_service().run_due(product_key),
            context=context(),
        )

    def archives() -> ProductArchiveService:
        service = management_service()
        return ProductArchiveService(service._engine, product_root=service._product_root)

    @app.post(
        "/api/v2/current/product-archives",
        response_model=ProductArchiveReceipt,
        tags=["product-current"],
    )
    def archive_products() -> ProductArchiveReceipt:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        return archives().create()

    @app.get(
        "/api/v2/current/product-archives/{archive_id}",
        response_model=ProductArchiveReceipt,
        tags=["product-current"],
    )
    def verify_product_archive(archive_id: str) -> ProductArchiveReceipt:
        require_actor_role(actor_context, required_role="operator")
        return archives().verify(archive_id)

    @app.get("/api/v2/current/product-archives/{archive_id}/download", tags=["product-current"])
    def download_product_archive(archive_id: str) -> FileResponse:
        require_actor_role(actor_context, required_role="operator")
        store = archives()
        receipt = store.verify(archive_id)
        return FileResponse(
            store.path(archive_id),
            media_type="application/zip",
            filename=f"products-{archive_id}.zip",
            headers={"X-Archive-SHA256": receipt.archive_sha256},
        )

    @app.delete(
        "/api/v2/current/products/{product_key}",
        status_code=204,
        tags=["product-current"],
    )
    def retire_current_product(
        product_key: str,
        request: CurrentProductRetirementRequest,
    ) -> Response:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()
        archives().require_unchanged_product(request.archive_id, product_key)
        management_service().retire(product_key, confirmation=request.confirmation)
        return Response(status_code=204)

    @app.post(
        "/api/v2/current/experiment-tasks/{task_id}/cancel",
        response_model=CurrentExperimentTaskSummaryResponse,
        tags=["experiment-current"],
    )
    def cancel_current_experiment_task(
        task_id: uuid.UUID,
    ) -> CurrentExperimentTaskSummaryResponse:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        return experiment_task_summary_response(
            task_control().cancel(task_id, actor_key=actor_key),
            context=context(),
        )

    @app.post(
        "/api/v2/current/experiment-tasks/{task_id}/retry",
        response_model=CurrentExperimentTaskSummaryResponse,
        status_code=202,
        tags=["experiment-current"],
    )
    def retry_current_experiment_task(
        task_id: uuid.UUID,
    ) -> CurrentExperimentTaskSummaryResponse:
        require_research_mutation()
        actor_key = require_actor_role(actor_context, required_role="researcher")
        return experiment_task_summary_response(
            task_control().retry(task_id, actor_key=actor_key),
            context=context(),
        )

    @app.delete(
        "/api/v2/current/experiment-tasks/{task_id}",
        status_code=204,
        tags=["experiment-current"],
    )
    def release_current_experiment_task(task_id: uuid.UUID) -> Response:
        actor_key = require_actor_role(actor_context, required_role="researcher")
        task_control().release(task_id, actor_key=actor_key)
        return Response(status_code=204)

    def require_timing_read() -> None:
        require_actor_role(actor_context, required_role="researcher")

    def require_timing_write() -> None:
        require_actor_role(actor_context, required_role="operator")
        require_product_mutation()

    app.include_router(
        product_timing_router(
            product_timing,
            require_read=require_timing_read,
            require_write=require_timing_write,
            write_enabled=runtime_release.manifest.contract_version not in {"0.25.0", "0.26.0", "0.30.0"},
        )
    )

    static_dir = static_directory or DEFAULT_STATIC_DIR
    if static_dir.exists():
        assets_dir = static_dir / "assets"
        if assets_dir.exists():
            resolved_assets_dir = assets_dir.resolve()

            @app.get("/assets/{asset_path:path}", include_in_schema=False)
            def static_asset(asset_path: str) -> FileResponse:
                target = (resolved_assets_dir / asset_path).resolve()
                try:
                    target.relative_to(resolved_assets_dir)
                except ValueError as error:
                    raise HTTPException(
                        status_code=404,
                        detail={"code": "static_resource_not_found"},
                    ) from error
                if not target.is_file():
                    raise HTTPException(
                        status_code=404,
                        detail={"code": "static_resource_not_found"},
                    )
                return FileResponse(target)

        @app.get("/favicon.ico", include_in_schema=False)
        def favicon() -> FileResponse:
            target = static_dir / "favicon.ico"
            if not target.is_file():
                raise HTTPException(
                    status_code=404,
                    detail={"code": "static_resource_not_found"},
                )
            return FileResponse(target)

        @app.get("/{frontend_path:path}", include_in_schema=False)
        def frontend(frontend_path: str) -> FileResponse:
            if frontend_path == "api" or frontend_path.startswith("api/"):
                raise HTTPException(
                    status_code=404,
                    detail={"code": "api_route_not_found"},
                )
            if Path(frontend_path).suffix:
                raise HTTPException(
                    status_code=404,
                    detail={"code": "static_resource_not_found"},
                )
            return FileResponse(static_dir / "index.html")

    if runtime_release.manifest.contract_version in {"0.25.0", "0.26.0", "0.30.0"}:
        from style_rotation.api.release_routes import retire_legacy_writes

        retire_legacy_writes(
            app, retire_experiments=runtime_release.manifest.contract_version == "0.25.0"
        )

    return app
