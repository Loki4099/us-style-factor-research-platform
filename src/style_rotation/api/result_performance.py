"""Shared compact presentation of the frozen evaluation and complete NAV path."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, cast

import numpy as np
import pandas as pd

from style_rotation.api.schemas import (
    CurrentExperimentExecutionStats,
    CurrentExperimentPerformance,
    CurrentExperimentResultMetric,
    CurrentExperimentResultSeriesPoint,
    CurrentExperimentResultWindow,
)
from style_rotation.experiment.evaluation_runtime import EvaluationRuntimeResult
from style_rotation.experiment.runtime import ExperimentRuntimeError


def performance_response(
    daily_path: pd.DataFrame,
    evaluation: EvaluationRuntimeResult,
    execution_stats: CurrentExperimentExecutionStats,
    *,
    max_points: int,
) -> CurrentExperimentPerformance:
    if not 2 <= max_points <= 2000:
        raise ValueError("performance_max_points_outside_bounds")
    path = _validated_path(daily_path)
    nav = path.net_nav.to_numpy(dtype=np.float64)
    path["drawdown"] = nav / np.maximum.accumulate(np.concatenate(([1.0], nav)))[1:] - 1
    sampled = _sample_path(path, max_points=max_points)
    return CurrentExperimentPerformance(
        quality_status=evaluation.quality_status,
        execution_stats=execution_stats,
        windows=evaluation_windows(evaluation),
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


def evaluation_windows(evaluation: EvaluationRuntimeResult) -> list[CurrentExperimentResultWindow]:
    window_frame = evaluation.windows.copy()
    metric_frame = evaluation.metrics.copy()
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
