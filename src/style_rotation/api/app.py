from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal, Protocol

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from style_rotation import __version__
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
from style_rotation.api.experiment_results import experiment_result_response
from style_rotation.api.experiment_tasks import (
    experiment_task_response,
    experiment_task_summary_response,
)
from style_rotation.api.schemas import (
    ApiContext,
    ApiError,
    CapabilitiesResponse,
    CurrentAssetPoolCatalogResponse,
    CurrentAssetPoolSummary,
    CurrentExperimentCompilationResponse,
    CurrentExperimentCompileRequest,
    CurrentExperimentResultResponse,
    CurrentExperimentTaskResponse,
    CurrentExperimentTaskSubmitRequest,
    CurrentExperimentTaskSummaryResponse,
    CurrentExperimentWindowChoicesRequest,
    CurrentExperimentWindowChoicesResponse,
    CurrentResearchDefenseMethod,
    CurrentResearchMethodCatalogResponse,
    CurrentResearchMethods,
    CurrentResearchModelMethod,
    CurrentResearchStrategyMethod,
    CurrentResearchStrategyPreset,
    CurrentRuntimeStatusResponse,
    DomainCapability,
    HealthResponse,
    QualitySummary,
    SessionContextResponse,
)
from style_rotation.architecture import DOMAIN_BOUNDARIES
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.config.current_release import validate_current_release_repository
from style_rotation.config.settings import get_settings
from style_rotation.data.asset_pool import AssetPoolProfile, AssetPoolService
from style_rotation.experiment.compilation import ExperimentCompilationError, ExperimentCompiler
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


class _CurrentDatabaseReader:
    def __init__(self, engine: Engine, database_url: str) -> None:
        self._engine = engine
        self._database_url = database_url

    def database_revision(self) -> str | None:
        return database_status_from_engine(self._engine, self._database_url).current_revision


def _resolve_root(project_root: Path, configured: str) -> Path:
    candidate = Path(configured)
    return (candidate if candidate.is_absolute() else project_root / candidate).resolve()


def _production_runtime(
    engine: Engine,
    *,
    project_root: Path,
) -> tuple[AssetPoolService, ExperimentTaskControl, ExperimentCompiler]:
    settings = get_settings()
    data_root = _resolve_root(project_root, settings.data_root)
    factor_root = _resolve_root(project_root, settings.factor_cache_directory)
    signal_root = _resolve_root(project_root, settings.signal_cache_directory)
    factor_root.mkdir(parents=True, exist_ok=True)
    signal_root.mkdir(parents=True, exist_ok=True)

    asset_pools = AssetPoolService(engine)
    runtime = ExperimentRuntime(
        run_contexts=RunContextService.from_asset_pool_service(
            asset_pools,
            project_root=project_root,
            data_root=data_root,
            maximum_cached_input_bundles=settings.experiment_input_cache_maximum_bundles,
        ),
        factors=FactorMaterializationService.from_engine(
            engine,
            factor_root=factor_root,
        ),
        signals=SignalMaterializationService(cache_root=signal_root),
    )
    tasks = ExperimentTaskControl(
        ExperimentTaskScheduler(
            runtime,
            maximum_concurrent_tasks=settings.experiment_maximum_concurrent_tasks,
            maximum_attempts=settings.experiment_maximum_attempts,
        )
    )
    return (
        asset_pools,
        tasks,
        ExperimentCompiler.from_engine(engine, tasks, data_root=data_root),
    )


def create_app(
    reader: DatabaseRevisionReader | None = None,
    *,
    static_directory: Path | None = None,
    current_runtime_state: CurrentRuntimeState | None = None,
    actor_context: ActorContext | None = None,
    asset_pools: AssetPoolService | None = None,
    experiment_tasks: ExperimentTaskControl | None = None,
    experiment_compiler: ExperimentCompiler | None = None,
) -> FastAPI:
    """Build the only executable MigratoryBird v0.24 HTTP application."""

    project_root = Path(__file__).resolve().parents[3]
    production_bootstrap = reader is None
    application_engine: Engine | None = None
    settings = get_settings()
    if production_bootstrap:
        validate_current_release_repository(project_root)
        application_engine = create_postgres_engine(settings.database_url)
        reader = _CurrentDatabaseReader(application_engine, settings.database_url)
        asset_pools, experiment_tasks, experiment_compiler = _production_runtime(
            application_engine,
            project_root=project_root,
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
            system_version=__version__,
            read_only=current_runtime_state.current().read_only,
        )

    def require_research_mutation() -> None:
        if not current_runtime_state.current().research_editing_allowed:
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

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if experiment_tasks is not None:
                experiment_tasks.close()
            if application_engine is not None:
                application_engine.dispose()

    app = FastAPI(
        title="MigratoryBird v0.24 Research API",
        version=__version__,
        description=(
            "The sole v0.24 Asset Pool, Factor, Research Method and ephemeral "
            "Experiment interface. Product operations are unavailable in v0.24 "
            "and remain fail-closed."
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
    app.state.asset_pools = asset_pools
    app.state.experiment_tasks = experiment_tasks
    app.state.experiment_compiler = experiment_compiler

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
            message_key=(
                "experiment_window_choice_stale" if stale else "experiment_draft_invalid"
            ),
        )

    @app.exception_handler(ValueError)
    async def value_error(request: Request, _error: ValueError) -> JSONResponse:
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
        available = {"catalog", "data", "factor", "signal", "model", "strategy", "experiment"}
        return CapabilitiesResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            domains=[
                DomainCapability(
                    key=item.key,
                    purpose=item.purpose,
                    upstream=list(item.upstream),
                    delivery_milestone=(
                        "not_scheduled" if item.key == "product" else item.delivery_milestone
                    ),
                    availability="available" if item.key in available else "planned",
                )
                for item in DOMAIN_BOUNDARIES
            ],
            endpoints=[
                "health",
                "runtime_status",
                "session",
                "asset_pools",
                "factor_library",
                "research_methods",
                "experiment_compilation",
                "experiment_tasks",
                "experiment_results",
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
                CurrentAssetPoolSummary.model_validate(item, from_attributes=True)
                for item in items
            ],
        )

    @app.get(
        "/api/v2/current/research-methods",
        response_model=CurrentResearchMethodCatalogResponse,
        tags=["research-method-current"],
    )
    def current_research_methods() -> CurrentResearchMethodCatalogResponse:
        methods = current_research_method_registry()
        return CurrentResearchMethodCatalogResponse(
            context=context(),
            quality=QualitySummary(state="ok"),
            methods=CurrentResearchMethods(
                models=[
                    CurrentResearchModelMethod.model_validate(item, from_attributes=True)
                    for item in methods.models
                ],
                strategies=[
                    CurrentResearchStrategyMethod.model_validate(item, from_attributes=True)
                    for item in methods.strategies
                ],
                strategy_presets=[
                    CurrentResearchStrategyPreset.model_validate(item, from_attributes=True)
                    for item in methods.strategy_presets
                ],
                defenses=[
                    CurrentResearchDefenseMethod.model_validate(item, from_attributes=True)
                    for item in methods.defenses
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

    return app
