"""Framework session HTTP boundary; types come from the framework contract."""

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response

from style_rotation.api.asset_market import AssetMarketView, read_asset_market
from style_rotation.api.errors import error_response, public_diagnostic_summary
from style_rotation.experiment.framework_session import (
    FrameworkCompiled,
    FrameworkDraft,
    FrameworkEvidence,
    FrameworkPathDetail,
    FrameworkResultSummary,
    FrameworkSessionService,
    FrameworkSubmit,
    FrameworkTask,
    FrameworkTaskDetail,
    FrameworkWindow,
)
from style_rotation.product.framework_promotion import FrameworkPromotionRequest, promote_framework
from style_rotation.product.promotion import ProductPromotionResult, ProductPromotionService


def framework_router(
    service: FrameworkSessionService | None,
    *,
    actor: Callable[[], str],
    mutation: Callable[[], None],
    promotions: ProductPromotionService | None = None,
    product_mutation: Callable[[], None] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2/current/framework", tags=["experiment-current"])

    def runtime() -> FrameworkSessionService:
        if service is None:
            raise HTTPException(503, detail={"code": "framework_runtime_unavailable"})
        return service

    @router.get("/asset-market/{channel}/{security_sid}", response_model=AssetMarketView)
    def market(channel: str, security_sid: UUID) -> AssetMarketView:
        actor()
        svc = runtime()
        return read_asset_market(
            svc.pools,
            svc.data_root,
            channel,
            security_sid,
            assets=(
                svc.contexts._unified_assets if getattr(svc, "unified_inputs", False) else None
            ),
        )

    @router.get("/source-readiness/{channel}")
    def source_readiness(channel: str, http_request: Request) -> dict[str, str]:
        actor()
        svc = runtime()
        try:
            pool = svc.pools.resolve(profile="research_backtest", activation_channel=channel)
            if getattr(svc, "unified_inputs", False):
                from style_rotation.data.manual_selection import pool_asset_identities

                identities = pool_asset_identities(svc.contexts._unified_assets, pool)
                if not identities:
                    raise ValueError("source_asset_catalog_empty")
                svc.pools.verify_dependencies(
                    pool, data_root=svc.data_root, excluded_roles=frozenset({"valuation_market"})
                )
                return {
                    "status": "ready",
                    "channel": channel,
                    "validation_scope": "catalog_and_reference_locations",
                    "configuration_validation": "required",
                }
            svc.pools.verify_dependencies(pool, data_root=svc.data_root)
            return {"status": "ready", "channel": channel}
        except (ValueError, LookupError, OSError) as error:
            return error_response(  # type: ignore[return-value]
                http_request,
                status_code=503,
                code="framework_data_unavailable",
                details={"channel": channel, "reason": public_diagnostic_summary(str(error))},
            )

    @router.post("/configuration-check")
    def configuration_check(request: FrameworkDraft, http_request: Request) -> dict[str, str]:
        actor()
        svc = runtime()
        try:
            if getattr(svc, "unified_inputs", False):
                from style_rotation.experiment.unified_inputs import (
                    resolve_unified_framework_inputs,
                )

                resolve_unified_framework_inputs(svc, request)
                return {"status": "valid"}
            window, _, _ = svc._resolve_window(request)
            from style_rotation.catalog.factor_selection import FactorExperimentSelection

            if isinstance(request.selection, FactorExperimentSelection):
                from style_rotation.experiment.factor_session import data_service

                data_service(svc).resolve(
                    tuple(
                        sorted(
                            {
                                f.factor_id
                                for b in request.selection.branches
                                for f in b.signals.factors
                            }
                        )
                    ),
                    investment=request.selection.investment,
                    start=window.input_history_start,
                    end=window.result_end_session,
                )
            else:
                svc.resolver.resolve(request.selection, window=window)
            return {"status": "valid"}
        except (ValueError, LookupError) as error:
            return error_response(  # type: ignore[return-value]
                http_request,
                status_code=422,
                code="framework_configuration_invalid",
                details={"reason": public_diagnostic_summary(str(error))},
            )

    @router.post("/window", response_model=FrameworkWindow)
    def window(request: FrameworkDraft, http_request: Request) -> FrameworkWindow:
        actor()
        try:
            return runtime().window(request)
        except (ValueError, LookupError) as error:
            reason = public_diagnostic_summary(str(error)) or "framework_configuration_invalid"
            if reason.startswith("data_publication_not_ready"):
                return error_response(
                    http_request,
                    status_code=503,
                    code="framework_data_unavailable",
                    details={"reason": reason},
                )
            return error_response(  # type: ignore[return-value]
                http_request,
                status_code=422,
                code="framework_configuration_invalid",
                details={"reason": reason},
            )

    @router.post("/compilations", response_model=FrameworkCompiled, status_code=201)
    def compile_plan(request: FrameworkDraft, http_request: Request) -> FrameworkCompiled:
        mutation()
        try:
            return runtime().compile(request, actor=actor())
        except (ValueError, LookupError) as error:
            reason = public_diagnostic_summary(str(error)) or "framework_configuration_invalid"
            if (
                reason.startswith(
                    ("Dataset ", "data_publication_not_ready", "signal_fact_projection_not_ready")
                )
                or reason == "dataset_manifest_missing"
            ):
                return error_response(  # type: ignore[return-value]
                    http_request,
                    status_code=503,
                    code="framework_data_unavailable",
                    details={"reason": reason},
                )
            parts = reason.split(":")
            details: dict[str, object] = {"reason": reason}
            if parts[0] == "framework_window_outside_ready_coverage" and len(parts) == 3:
                details.update(field="window", earliest_start=parts[1], latest_end=parts[2])
            return error_response(  # type: ignore[return-value]
                http_request,
                status_code=422,
                code="framework_configuration_invalid",
                details=details,
            )

    @router.post("/tasks", response_model=FrameworkTask, status_code=202)
    def submit(request: FrameworkSubmit) -> FrameworkTask:
        mutation()
        try:
            return runtime().submit(request, actor=actor())
        except LookupError as error:
            if str(error).startswith("data_publication_not_ready"):
                from fastapi import HTTPException

                raise HTTPException(503, "data_publication_not_ready") from error
            raise

    @router.get("/tasks", response_model=list[FrameworkTask])
    def tasks() -> list[FrameworkTask]:
        owner, svc = actor(), runtime()
        with svc.lock:
            return [
                svc.get(tid, actor=owner)
                for tid, pid in svc.task_plans.items()
                if svc.plans[pid].owner == owner
            ]

    @router.get("/tasks/{task_id}", response_model=FrameworkTask)
    def status(task_id: UUID, request: Request, response: Response) -> FrameworkTask:
        task = runtime().get(task_id, actor=actor())
        etag = f'"framework-{task_id}-{task.revision}"'
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)  # type: ignore[return-value]
        response.headers.update(headers)
        return task

    @router.get("/tasks/{task_id}/detail", response_model=FrameworkTaskDetail)
    def task_detail(task_id: UUID) -> FrameworkTaskDetail:
        return runtime().task_detail(task_id, actor=actor())

    @router.post("/tasks/{task_id}/retry", response_model=FrameworkTask)
    def retry(task_id: UUID) -> FrameworkTask:
        mutation()
        return runtime().retry(task_id, actor=actor())

    @router.delete("/compilations/{compiled_id}", status_code=204)
    def release_compilation(compiled_id: UUID) -> Response:
        mutation()
        runtime().release_compilation(compiled_id, actor=actor())
        return Response(status_code=204)

    @router.post("/tasks/{task_id}/cancel", response_model=FrameworkTask)
    def cancel(task_id: UUID) -> FrameworkTask:
        mutation()
        return runtime().cancel(task_id, actor=actor())

    @router.get("/tasks/{task_id}/result", response_model=FrameworkResultSummary)
    def result(task_id: UUID) -> FrameworkResultSummary:
        return runtime().result(task_id, actor=actor())

    @router.get("/tasks/{task_id}/result/{result_id}", response_model=FrameworkEvidence)
    def evidence(task_id: UUID, result_id: UUID) -> FrameworkEvidence:
        return runtime().evidence(task_id, result_id, actor=actor())

    @router.get("/tasks/{task_id}/result/{result_id}/detail", response_model=FrameworkPathDetail)
    def detail(
        task_id: UUID,
        result_id: UUID,
        max_points: int = Query(default=600, ge=10, le=2000),
    ) -> FrameworkPathDetail:
        return runtime().detail(task_id, result_id, actor=actor(), max_points=max_points)

    @router.delete("/tasks/{task_id}", status_code=204)
    def release(task_id: UUID) -> Response:
        mutation()
        runtime().release(task_id, actor=actor())
        return Response(status_code=204)

    @router.post("/tasks/{task_id}/promote-product", response_model=ProductPromotionResult)
    def promote(task_id: UUID, request: FrameworkPromotionRequest) -> ProductPromotionResult:
        owner = actor()
        if product_mutation is not None:
            product_mutation()
        else:
            mutation()
        if promotions is None:
            raise HTTPException(503, detail={"code": "product_promotion_runtime_unavailable"})
        return promote_framework(promotions, runtime(), task_id, request, actor=owner)

    return router
