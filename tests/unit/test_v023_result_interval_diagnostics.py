from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from style_rotation.experiment.result_interval_diagnostics import (
    FrozenNormalizedNavPoint,
    ResultIntervalDiagnosticError,
    calculate_result_interval_diagnostic,
    rebuild_series_points,
)

D = Decimal


def _point(day: date, value: str) -> FrozenNormalizedNavPoint:
    return FrozenNormalizedNavPoint(day, D(value))


def test_rebuild_series_preserves_full_history_first_session_return() -> None:
    points = rebuild_series_points(
        (
            _point(date(2020, 1, 2), "0.99"),
            _point(date(2020, 1, 3), "1.0098"),
        )
    )

    assert points[0].daily_return == D("-0.01")
    assert points[1].daily_return == D("0.02")


def test_trailing_window_inherits_prior_nav_and_recalculates_local_drawdown() -> None:
    days = (
        date(2022, 8, 24),
        date(2022, 8, 25),
        date(2023, 8, 25),
        date(2024, 8, 26),
        date(2025, 8, 25),
        date(2026, 8, 25),
    )
    strategy = tuple(
        _point(day, value)
        for day, value in zip(
            days,
            ("2", "1.8", "2.1", "1.9", "2.2", "2.0"),
            strict=True,
        )
    )
    benchmark = tuple(
        _point(day, value)
        for day, value in zip(
            days,
            ("1", "1.1", "1.2", "1.3", "1.4", "1.5"),
            strict=True,
        )
    )
    reserve = {day: D("0") for day in days[1:]}

    diagnostic = calculate_result_interval_diagnostic(
        strategy_path=strategy,
        benchmark_path=benchmark,
        reserve_returns=reserve,
        template_key="trailing_4_years",
        as_of_date=days[-1],
    )

    assert diagnostic.available
    assert diagnostic.interval.normalization_nav_date == days[0]
    assert diagnostic.strategy_series[0].daily_return == D("-0.1")
    assert diagnostic.strategy_series[0].nav == D("0.9")
    assert diagnostic.strategy is not None
    assert diagnostic.strategy.metrics["maximum_drawdown"].value == D("-0.1")


def test_full_history_uses_zero_reserve_only_for_initial_session() -> None:
    days = (date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6))
    strategy = tuple(
        _point(day, value)
        for day, value in zip(days, ("1", "1.01", "1.02"), strict=True)
    )
    benchmark = tuple(
        _point(day, value)
        for day, value in zip(days, ("1", "1", "1.01"), strict=True)
    )

    with pytest.raises(ResultIntervalDiagnosticError, match="2025-01-03"):
        calculate_result_interval_diagnostic(
            strategy_path=strategy,
            benchmark_path=benchmark,
            reserve_returns={days[-1]: D("0")},
            template_key="full_history",
            as_of_date=days[-1],
        )


def test_insufficient_trailing_history_is_excluded_without_metrics() -> None:
    days = (date(2024, 1, 2), date(2026, 1, 2))
    path = tuple(
        _point(day, value)
        for day, value in zip(days, ("1", "1.2"), strict=True)
    )

    diagnostic = calculate_result_interval_diagnostic(
        strategy_path=path,
        benchmark_path=path,
        reserve_returns={days[-1]: D("0")},
        template_key="trailing_4_years",
        as_of_date=days[-1],
    )

    assert not diagnostic.available
    assert diagnostic.interval.exclusion_reason == "insufficient_history"
    assert diagnostic.strategy is None
