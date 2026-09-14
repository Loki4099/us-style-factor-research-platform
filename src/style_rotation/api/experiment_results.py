"""Compact HTTP projection for one ephemeral v0.24 experiment result."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, cast

import numpy as np
import pandas as pd

from style_rotation.api.errors import public_diagnostic_summary
from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentBranchFailure,
    CurrentExperimentBranchResult,
    CurrentExperimentExecutionStats,
    CurrentExperimentResultMetric,
    CurrentExperimentResultResponse,
    CurrentExperimentResultSeriesPoint,
    CurrentExperimentResultWindow,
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
    path = _validated_path(cell.backtest.daily_path)
    net_nav = path["net_nav"].to_numpy(dtype=np.float64)
    peaks = np.maximum.accumulate(np.concatenate(([1.0], net_nav)))[1:]
    path["drawdown"] = net_nav / peaks - 1.0
    sampled = _sample_path(path, max_points=max_points)
    windows = _windows(cell)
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
        quality_status=cell.evaluation.quality_status,
        execution_stats=CurrentExperimentExecutionStats(
            session_count=cell.backtest.stats.session_count,
            decision_count=cell.backtest.stats.decision_count,
            trade_count=cell.backtest.stats.trade_count,
            unique_traded_security_count=cell.backtest.stats.unique_traded_security_count,
            input_panel_reused=cell.backtest.stats.input_panel_reused,
            gross_path_reused=cell.backtest.stats.gross_path_reused,
        ),
        windows=windows,
        total_path_points=len(path),
        returned_path_points=len(sampled),
        series=[
            CurrentExperimentResultSeriesPoint(
                session_date=_date(row.session_date),
                gross_nav=_finite_float(row.gross_nav),
                net_nav=_finite_float(row.net_nav),
                benchmark_nav=_finite_float(row.benchmark_nav),
                drawdown=min(0.0, _finite_float(row.drawdown)),
            )
            for row in sampled.itertuples(index=False)
        ],
    )


def _windows(cell: ExperimentCellResult) -> list[CurrentExperimentResultWindow]:
    window_frame = cell.evaluation.windows.copy()
    metric_frame = cell.evaluation.metrics.copy()
    result: list[CurrentExperimentResultWindow] = []
    for row in window_frame.itertuples(index=False):
        window_key = str(row.window_key)
        local_metrics = metric_frame.loc[metric_frame["window_key"].astype(str).eq(window_key)]
        metrics = [
            CurrentExperimentResultMetric(
                scope=cast(Any, metric.scope),
                metric_key=cast(Any, metric.metric_key),
                value=_optional_float(metric.value),
                reason_code=_optional_text(metric.reason_code),
                observation_count=int(metric.observation_count),
            )
            for metric in local_metrics.itertuples(index=False)
        ]
        observations = max((item.observation_count for item in metrics), default=0)
        result.append(
            CurrentExperimentResultWindow(
                window_key=cast(Any, window_key),
                availability_status=cast(Any, str(row.availability_status)),
                exclusion_reason=_optional_text(row.exclusion_reason),
                requested_start=_date(row.requested_start),
                requested_end=_date(row.requested_end),
                resolved_start=_optional_date(row.resolved_start),
                resolved_end=_optional_date(row.resolved_end),
                observation_count=observations,
                metrics=metrics,
            )
        )
    return result


def _validated_path(frame: pd.DataFrame) -> pd.DataFrame:
    required = ["session_date", "gross_nav", "net_nav", "benchmark_nav"]
    if frame.empty or not set(required).issubset(frame.columns):
        raise ExperimentRuntimeError("experiment_result_path_is_invalid")
    result = frame.loc[:, required].copy()
    result["session_date"] = pd.to_datetime(result["session_date"], errors="raise").dt.date
    result = result.sort_values("session_date", kind="mergesort").reset_index(drop=True)
    values = result[["gross_nav", "net_nav", "benchmark_nav"]].to_numpy(dtype=np.float64)
    if result["session_date"].duplicated().any() or not np.isfinite(values).all():
        raise ExperimentRuntimeError("experiment_result_path_is_invalid")
    if bool((values <= 0).any()):
        raise ExperimentRuntimeError("experiment_result_path_is_invalid")
    return result


def _sample_path(frame: pd.DataFrame, *, max_points: int) -> pd.DataFrame:
    if len(frame) <= max_points:
        return frame
    positions: set[int] = {0, len(frame) - 1}
    risk_extrema = (
        int(frame["net_nav"].to_numpy(dtype=np.float64).argmax()),
        int(frame["drawdown"].to_numpy(dtype=np.float64).argmin()),
        int(frame["gross_nav"].to_numpy(dtype=np.float64).argmax()),
        int(frame["benchmark_nav"].to_numpy(dtype=np.float64).argmax()),
        int(frame["net_nav"].to_numpy(dtype=np.float64).argmin()),
        int(frame["gross_nav"].to_numpy(dtype=np.float64).argmin()),
        int(frame["benchmark_nav"].to_numpy(dtype=np.float64).argmin()),
    )
    for position in risk_extrema:
        if len(positions) >= max_points:
            break
        positions.add(position)
    if len(positions) < max_points:
        uniform_positions = np.linspace(
            0,
            len(frame) - 1,
            num=max_points,
            dtype=np.int64,
        )
        for uniform_position in uniform_positions:
            if len(positions) >= max_points:
                break
            positions.add(int(uniform_position))
    return frame.iloc[sorted(positions)].reset_index(drop=True)


def _date(value: object) -> date:
    if isinstance(value, date):
        return value
    return cast(date, pd.Timestamp(value).date())


def _optional_date(value: object) -> date | None:
    return None if pd.isna(value) else _date(value)


def _finite_float(value: object) -> float:
    result = float(value)  # type: ignore[arg-type]
    if not math.isfinite(result):
        raise ExperimentRuntimeError("experiment_result_contains_non_finite_value")
    return result


def _optional_float(value: object) -> float | None:
    return None if pd.isna(value) else _finite_float(value)


def _optional_text(value: object) -> str | None:
    return None if pd.isna(value) else str(value)


__all__ = ["experiment_result_response"]
