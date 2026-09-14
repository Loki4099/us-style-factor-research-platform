"""Framework session HTTP boundary; types come from the framework contract."""

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.experiment.framework_session import (
    FrameworkCompiled,
    FrameworkDraft,
    FrameworkEvidence,
    FrameworkResultSummary,
    FrameworkSessionService,
    FrameworkSubmit,
    FrameworkTask,
)


def framework_router(
    service: FrameworkSessionService | None,
    *,
    actor: Callable[[], str],
    mutation: Callable[[], None],
) -> APIRouter:
    router = APIRouter(prefix="/api/v2/current/framework", tags=["experiment-current"])

    def runtime() -> FrameworkSessionService:
        if service is None:
            raise HTTPException(503, detail={"code": "framework_runtime_unavailable"})
        return service

    @router.post("/compilations", response_model=FrameworkCompiled, status_code=201)
    def compile_plan(request: FrameworkDraft) -> FrameworkCompiled:
        mutation()
        try:
            return runtime().compile(request, actor=actor())
        except (ValueError, LookupError) as error:
            raise HTTPException(
                422,
                detail={
                    "code": "framework_configuration_invalid",
                    "message": public_diagnostic_summary(str(error)),
                },
            ) from error

    @router.post("/tasks", response_model=FrameworkTask, status_code=202)
    def submit(request: FrameworkSubmit) -> FrameworkTask:
        mutation()
        return runtime().submit(request, actor=actor())

    @router.get("/tasks/{task_id}", response_model=FrameworkTask)
    def status(task_id: UUID) -> FrameworkTask:
        return runtime().get(task_id, actor=actor())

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

    @router.delete("/tasks/{task_id}", status_code=204)
    def release(task_id: UUID) -> Response:
        mutation()
        runtime().release(task_id, actor=actor())
        return Response(status_code=204)

    return router
