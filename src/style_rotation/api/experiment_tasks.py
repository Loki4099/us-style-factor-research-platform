"""Thin HTTP representation for the ephemeral v0.24 experiment task state."""

from __future__ import annotations

import re
from typing import cast

from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentProgressEvent,
    CurrentExperimentStageDiagnostic,
    CurrentExperimentTaskAttempt,
    CurrentExperimentTaskFailure,
    CurrentExperimentTaskResponse,
    QualityState,
    QualitySummary,
)
from style_rotation.experiment.runtime import (
    EXPERIMENT_STAGE_ORDER,
    ExperimentStageDiagnostic,
    ExperimentTaskAttempt,
    ExperimentTaskFailure,
    ExperimentTaskSnapshot,
    task_stage_diagnostics,
)

_INTERNAL_ERROR_MARKERS = ("Traceback", 'File "', "/src/")
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\")


def experiment_task_response(
    snapshot: ExperimentTaskSnapshot,
    *,
    context: ApiContext,
) -> CurrentExperimentTaskResponse:
    quality_state = cast(
        QualityState,
        {
            "queued": "partial",
            "running": "partial",
            "completed": "ok",
            "failed": "error",
            "cancelled": "warning",
        }[snapshot.status],
    )
    completed_stages = {item.stage_key for item in snapshot.events if item.status == "completed"}
    current_stage = snapshot.events[-1].stage_key if snapshot.events else None
    current_diagnostics = task_stage_diagnostics(snapshot)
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
                if snapshot.status in {"failed", "cancelled"}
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
        result_available=snapshot.result is not None,
        attempt_count=snapshot.attempt_count,
        maximum_attempts=snapshot.maximum_attempts,
        cancellation_requested=snapshot.cancellation_requested,
        retry_available=snapshot.retry_available,
        input_bundle_reused=input_load.reused if input_load is not None else None,
        input_load_elapsed_seconds=(
            input_load.elapsed_seconds if input_load is not None else None
        ),
        failure=_failure_response(snapshot.failure),
        error_summary=_public_error(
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
        summary=_public_error(item.summary) or "The experiment runtime recorded an error.",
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


def _public_error(error: str | None) -> str | None:
    if not error:
        return None
    first_line = error.splitlines()[0].strip()
    if any(marker in first_line for marker in _INTERNAL_ERROR_MARKERS) or _WINDOWS_PATH.search(
        first_line
    ):
        return "The experiment runtime recorded an internal error."
    return first_line[:500]


__all__ = ["experiment_task_response"]
