"""Compact HTTP projection for one ephemeral v0.24 experiment result."""

from __future__ import annotations

from typing import Any, cast

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.api.result_performance import performance_response
from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentBranchFailure,
    CurrentExperimentBranchResult,
    CurrentExperimentExecutionStats,
    CurrentExperimentResultResponse,
    CurrentExperimentTimingResult,
    QualitySummary,
)
from style_rotation.experiment.runtime import (
    ExperimentBranchFailure,
    ExperimentCellResult,
    ExperimentRuntimeError,
    ExperimentTaskSnapshot,
)


def experiment_result_response(
    snapshot: ExperimentTaskSnapshot,
    *,
    context: ApiContext,
    max_points: int,
) -> CurrentExperimentResultResponse:
    """Map only stable result evidence; runtime objects never cross the API boundary."""

    result = snapshot.result
    if snapshot.status not in {"completed", "incomplete"} or result is None:
        raise ExperimentRuntimeError("experiment_result_is_not_available")
    branches = [_branch_result(cell, max_points=max_points) for cell in result.cells]
    if not branches:
        raise ExperimentRuntimeError("experiment_result_has_no_branches")
    warning_codes = sorted(
        {branch.quality_status for branch in branches if branch.quality_status != "passed"}
    )
    return CurrentExperimentResultResponse(
        context=context,
        quality=QualitySummary(
            state="warning" if warning_codes or result.branch_failures else "ok",
            codes=(
                ["experiment.task_incomplete", *warning_codes]
                if result.branch_failures
                else warning_codes
            ),
        ),
        task_id=result.task_id,
        task_status=cast(Any, snapshot.status),
        product_promotion_allowed=snapshot.promotion_allowed,
        plan_fingerprint=result.plan_fingerprint,
        run_context_id=result.context.run_context_id,
        asset_pool_revision_id=result.context.asset_pool_revision_id,
        requested_start=result.context.window.requested_start,
        requested_end=result.context.window.requested_end,
        branches=branches,
        branch_failures=[_branch_failure_result(item) for item in result.branch_failures],
    )


def _branch_failure_result(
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


def _branch_result(
    cell: ExperimentCellResult,
    *,
    max_points: int,
) -> CurrentExperimentBranchResult:
    request = cell.strategy.request
    return CurrentExperimentBranchResult(
        timing=None
        if cell.timing is None
        else CurrentExperimentTimingResult(
            method_key=cell.timing.method.method_key,
            factor_definition_id=cell.timing.stream.binding.factor_definition_id,
            anchor_security=cell.timing.stream.binding.anchor_security,
            observation_count=len(cell.timing.stream.events),
            decision_count=len(cell.timing.decisions),
            fingerprint=cell.timing.fingerprint,
        ),
        experiment_run_id=cell.experiment_run_id,
        result_id=cell.backtest.result_id,
        evaluation_id=cell.evaluation.evaluation_id,
        model_member_id=request.model_member_id,
        strategy_member_id=request.strategy_member_id,
        strategy_variant_key=request.variant_key,
        strategy_preset_key=request.preset_key,
        schedule_key=cell.strategy.schedule.schedule_key,
        cost_profile_key=cast(Any, cell.backtest.request.cost_profile_key),
        defense_variant_key=request.defense_variant_key,
        **performance_response(
            cell.backtest.daily_path,
            cell.evaluation,
            CurrentExperimentExecutionStats(
                session_count=cell.backtest.stats.session_count,
                decision_count=cell.backtest.stats.decision_count,
                trade_count=cell.backtest.stats.trade_count,
                unique_traded_security_count=cell.backtest.stats.unique_traded_security_count,
                input_panel_reused=cell.backtest.stats.input_panel_reused,
                gross_path_reused=cell.backtest.stats.gross_path_reused,
            ),
            max_points=max_points,
        ).model_dump(),
    )


__all__ = ["experiment_result_response"]
