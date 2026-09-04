"""Thin HTTP representation for the ephemeral v0.24 experiment task state."""

from __future__ import annotations

from typing import cast

from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentProgressEvent,
    CurrentExperimentTaskResponse,
    QualityState,
    QualitySummary,
)
from style_rotation.experiment.runtime import (
    EXPERIMENT_STAGE_ORDER,
    ExperimentTaskSnapshot,
)

_INTERNAL_ERROR_MARKERS = ("Traceback", 'File "', "/src/")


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
        error_summary=_public_error(snapshot.error),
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


def _public_error(error: str | None) -> str | None:
    if not error:
        return None
    first_line = error.splitlines()[0].strip()
    if any(marker in first_line for marker in _INTERNAL_ERROR_MARKERS) or (
        len(first_line) >= 3 and first_line[0].isalpha() and first_line[1:3] == ":\\"
    ):
        return "The experiment runtime recorded an internal error."
    return first_line[:500]


__all__ = ["experiment_task_response"]
