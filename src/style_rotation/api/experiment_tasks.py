"""Thin HTTP representation for the ephemeral v0.24 experiment task state."""

from __future__ import annotations

from typing import cast

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentBranchFailure,
    CurrentExperimentProgressEvent,
    CurrentExperimentStageDiagnostic,
    CurrentExperimentTaskAttempt,
    CurrentExperimentTaskFailure,
    CurrentExperimentTaskResponse,
    CurrentExperimentTaskSummaryResponse,
    QualityState,
    QualitySummary,
)
from style_rotation.experiment.runtime import (
    EXPERIMENT_STAGE_ORDER,
    ExperimentBranchFailure,
    ExperimentStageDiagnostic,
    ExperimentTaskAttempt,
    ExperimentTaskFailure,
    ExperimentTaskSnapshot,
    task_stage_diagnostics,
)


def experiment_task_summary_response(
    snapshot: ExperimentTaskSnapshot,
    *,
    context: ApiContext,
) -> CurrentExperimentTaskSummaryResponse:
    quality_state = _quality_state(snapshot)
    diagnostics = task_stage_diagnostics(snapshot)
    completed_stages = {item.stage_key for item in diagnostics if item.status == "completed"}
    current = diagnostics[-1] if diagnostics else None
    return CurrentExperimentTaskSummaryResponse(
        context=context,
        quality=QualitySummary(
            state=quality_state,
            codes=(
                [f"experiment.task_{snapshot.status}"]
                if snapshot.status in {"incomplete", "failed", "cancelled"}
                else []
            ),
        ),
        task_id=snapshot.task_id,
        plan_fingerprint=snapshot.plan_fingerprint,
        status=snapshot.status,
        submitted_at=snapshot.submitted_at,
        updated_at=snapshot.updated_at,
        revision=snapshot.revision,
        current_stage=current.stage_key if current is not None else None,
        current_stage_completed_units=current.completed_units if current is not None else 0,
        current_stage_total_units=current.total_units if current is not None else 0,
        current_stage_elapsed_seconds=current.elapsed_seconds if current is not None else None,
        completed_stage_count=len(completed_stages),
        total_stage_count=len(EXPERIMENT_STAGE_ORDER),
        result_available=bool(snapshot.result is not None and snapshot.result.cells),
        successful_branch_count=(
            len(snapshot.result.cells) if snapshot.result is not None else 0
        ),
        failed_branch_count=(
            len(snapshot.result.branch_failures) if snapshot.result is not None else 0
        ),
        product_promotion_allowed=snapshot.promotion_allowed,
        attempt_count=snapshot.attempt_count,
        maximum_attempts=snapshot.maximum_attempts,
        cancellation_requested=snapshot.cancellation_requested,
        retry_available=snapshot.retry_available,
        failure=_failure_response(snapshot.failure),
        error_summary=public_diagnostic_summary(
            snapshot.failure.summary if snapshot.failure is not None else snapshot.error
        ),
    )


def experiment_task_response(
    snapshot: ExperimentTaskSnapshot,
    *,
    context: ApiContext,
) -> CurrentExperimentTaskResponse:
    quality_state = _quality_state(snapshot)
    current_diagnostics = task_stage_diagnostics(snapshot)
    completed_stages = {
        item.stage_key for item in current_diagnostics if item.status == "completed"
    }
    current_stage = snapshot.events[-1].stage_key if snapshot.events else None
    input_load = (
        getattr(snapshot.result, "input_load_diagnostic", None)
        if snapshot.result is not None
        else None
    )
    return CurrentExperimentTaskResponse(
        context=context,
        quality=QualitySummary(
            state=quality_state,
            codes=(
                [f"experiment.task_{snapshot.status}"]
                if snapshot.status in {"incomplete", "failed", "cancelled"}
                else []
            ),
        ),
        task_id=snapshot.task_id,
        plan_fingerprint=snapshot.plan_fingerprint,
        status=snapshot.status,
        submitted_at=snapshot.submitted_at,
        updated_at=snapshot.updated_at,
        revision=snapshot.revision,
        current_stage=current_stage,
        completed_stage_count=len(completed_stages),
        total_stage_count=len(EXPERIMENT_STAGE_ORDER),
        result_available=bool(snapshot.result is not None and snapshot.result.cells),
        successful_branch_count=(
            len(snapshot.result.cells) if snapshot.result is not None else 0
        ),
        failed_branch_count=(
            len(snapshot.result.branch_failures) if snapshot.result is not None else 0
        ),
        product_promotion_allowed=snapshot.promotion_allowed,
        attempt_count=snapshot.attempt_count,
        maximum_attempts=snapshot.maximum_attempts,
        cancellation_requested=snapshot.cancellation_requested,
        retry_available=snapshot.retry_available,
        input_bundle_reused=input_load.reused if input_load is not None else None,
        input_load_elapsed_seconds=(
            input_load.elapsed_seconds if input_load is not None else None
        ),
        failure=_failure_response(snapshot.failure),
        error_summary=public_diagnostic_summary(
            snapshot.failure.summary if snapshot.failure is not None else snapshot.error
        ),
        stage_diagnostics=[_stage_response(item) for item in current_diagnostics],
        attempts=[
            _attempt_response(
                item,
                live_stages=(
                    current_diagnostics
                    if item.status == "running" and item is snapshot.attempts[-1]
                    else None
                ),
            )
            for item in snapshot.attempts
        ],
        events=[
            CurrentExperimentProgressEvent(
                experiment_run_id=item.experiment_run_id,
                stage_key=item.stage_key,
                completed_units=item.completed_units,
                total_units=item.total_units,
                status=item.status,
                updated_at=item.updated_at,
            )
            for item in snapshot.events
        ],
        branch_failures=[
            _branch_failure_response(item)
            for item in (
                snapshot.result.branch_failures if snapshot.result is not None else ()
            )
        ],
    )


def _quality_state(snapshot: ExperimentTaskSnapshot) -> QualityState:
    return cast(
        QualityState,
        {
            "queued": "partial",
            "running": "partial",
            "completed": "ok",
            "incomplete": "warning",
            "failed": "error",
            "cancelled": "warning",
        }[snapshot.status],
    )


def _stage_response(item: ExperimentStageDiagnostic) -> CurrentExperimentStageDiagnostic:
    return CurrentExperimentStageDiagnostic(
        stage_key=item.stage_key,
        status=item.status,
        completed_units=item.completed_units,
        total_units=item.total_units,
        started_at=item.started_at,
        updated_at=item.updated_at,
        elapsed_seconds=item.elapsed_seconds,
    )


def _failure_response(item: ExperimentTaskFailure | None) -> CurrentExperimentTaskFailure | None:
    if item is None:
        return None
    return CurrentExperimentTaskFailure(
        kind=item.kind,
        retryable=item.retryable,
        stage_key=item.stage_key,
        last_completed_stage=item.last_completed_stage,
        error_type=item.error_type,
        summary=public_diagnostic_summary(item.summary)
        or "The experiment runtime recorded an error.",
        occurred_at=item.occurred_at,
    )


def _branch_failure_response(
    item: ExperimentBranchFailure,
) -> CurrentExperimentBranchFailure:
    return CurrentExperimentBranchFailure(
        cell_request_id=item.cell_request_id,
        experiment_run_id=item.experiment_run_id,
        stage_key=item.stage_key,
        blocked_stages=list(item.blocked_stages),
        error_type=item.error_type,
        summary=public_diagnostic_summary(item.summary) or "An experiment branch failed.",
        occurred_at=item.occurred_at,
    )


def _attempt_response(
    item: ExperimentTaskAttempt,
    *,
    live_stages: tuple[ExperimentStageDiagnostic, ...] | None,
) -> CurrentExperimentTaskAttempt:
    return CurrentExperimentTaskAttempt(
        attempt_number=item.attempt_number,
        status=item.status,
        started_at=item.started_at,
        finished_at=item.finished_at,
        stages=[_stage_response(stage) for stage in (live_stages or item.stages)],
        failure=_failure_response(item.failure),
    )


__all__ = [
    "experiment_task_response",
    "experiment_task_summary_response",
]
