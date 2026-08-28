from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from style_rotation.experiment.intervals import (
    IntervalTemplateKey,
    ResolvedInterval,
    resolve_interval,
    slice_carry_in_series,
)
from style_rotation.experiment.performance import (
    IntervalPerformance,
    calculate_absolute_performance,
    calculate_relative_performance,
)
from style_rotation.metrics.types import SeriesPoint

ONE = Decimal(1)
ZERO = Decimal(0)


class ResultIntervalDiagnosticError(RuntimeError):
    """Raised when frozen Result paths cannot form an exact interval diagnostic."""


@dataclass(frozen=True, slots=True)
class FrozenNormalizedNavPoint:
    session_date: date
    normalized_value: Decimal


@dataclass(frozen=True, slots=True)
class ResultIntervalDiagnostic:
    interval: ResolvedInterval
    strategy_series: tuple[SeriesPoint, ...]
    benchmark_series: tuple[SeriesPoint, ...]
    strategy: IntervalPerformance | None
    benchmark: IntervalPerformance | None
    relative: IntervalPerformance | None

    @property
    def available(self) -> bool:
        return self.interval.availability_status == "eligible"


def rebuild_series_points(
    source: Sequence[FrozenNormalizedNavPoint],
) -> tuple[SeriesPoint, ...]:
    """Rebuild exact daily returns from one complete frozen normalized NAV path."""

    if not source:
        raise ResultIntervalDiagnosticError("frozen normalized NAV path is empty")
    dates = tuple(item.session_date for item in source)
    if dates != tuple(sorted(set(dates))):
        raise ResultIntervalDiagnosticError(
            "frozen normalized NAV dates must be unique and sorted"
        )
    if any(
        not item.normalized_value.is_finite() or item.normalized_value <= ZERO
        for item in source
    ):
        raise ResultIntervalDiagnosticError(
            "frozen normalized NAV values must be finite and positive"
        )
    previous = ONE
    result: list[SeriesPoint] = []
    with localcontext() as context:
        context.prec = 40
        for item in source:
            daily_return = item.normalized_value / previous - ONE
            result.append(
                SeriesPoint(item.session_date, daily_return, item.normalized_value)
            )
            previous = item.normalized_value
    return tuple(result)


def calculate_result_interval_diagnostic(
    *,
    strategy_path: Sequence[FrozenNormalizedNavPoint],
    benchmark_path: Sequence[FrozenNormalizedNavPoint],
    reserve_returns: Mapping[date, Decimal],
    template_key: IntervalTemplateKey,
    as_of_date: date,
) -> ResultIntervalDiagnostic:
    """Derive one carry-in diagnostic without rerunning the frozen strategy path."""

    strategy_points = rebuild_series_points(strategy_path)
    benchmark_points = rebuild_series_points(benchmark_path)
    strategy_dates = tuple(point.nav_date for point in strategy_points)
    benchmark_dates = tuple(point.nav_date for point in benchmark_points)
    if strategy_dates != benchmark_dates:
        raise ResultIntervalDiagnosticError(
            "strategy and benchmark frozen NAV dates must align exactly"
        )
    interval = resolve_interval(
        template_key=template_key,
        path_dates=strategy_dates,
        as_of_date=as_of_date,
        initialization_policy="carry_in",
    )
    if interval.availability_status == "excluded":
        return ResultIntervalDiagnostic(interval, (), (), None, None, None)
    strategy_series = slice_carry_in_series(strategy_points, interval)
    benchmark_series = slice_carry_in_series(benchmark_points, interval)
    risk_free = _aligned_reserve_returns(
        strategy_series.points,
        reserve_returns,
        full_path_start=strategy_dates[0],
    )
    strategy_result = calculate_absolute_performance(strategy_series, risk_free)
    benchmark_result = calculate_absolute_performance(benchmark_series, risk_free)
    relative_result = calculate_relative_performance(
        strategy_series, benchmark_series, risk_free
    )
    return ResultIntervalDiagnostic(
        interval,
        strategy_series.points,
        benchmark_series.points,
        strategy_result,
        benchmark_result,
        relative_result,
    )


def _aligned_reserve_returns(
    points: tuple[SeriesPoint, ...],
    reserve_returns: Mapping[date, Decimal],
    *,
    full_path_start: date,
) -> tuple[Decimal, ...]:
    result: list[Decimal] = []
    for point in points:
        if point.nav_date == full_path_start:
            value = ZERO
        else:
            try:
                value = reserve_returns[point.nav_date]
            except KeyError as error:
                raise ResultIntervalDiagnosticError(
                    "frozen Reserve interval is missing for NAV session "
                    f"{point.nav_date.isoformat()}"
                ) from error
        if not value.is_finite():
            raise ResultIntervalDiagnosticError(
                "frozen Reserve interval returns must remain finite"
            )
        result.append(value)
    return tuple(result)
