from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal

from style_rotation.runtime.aggregation_runtime import flat_equal_weight_mean

PanelKey = tuple[str, date]
Panel = dict[PanelKey, Decimal | None]
QUANTUM = Decimal("1e-18")
TOTAL_RETURN_IMPLEMENTATION = "style_rotation.v022.processing.total_return_v1"
MOVING_AVERAGE_RATIO_IMPLEMENTATION = "style_rotation.v022.processing.moving_average_ratio_v1"
AMIHUD_DAILY_PRIMITIVES_IMPLEMENTATION = (
    "style_rotation.v022.processing.amihud_daily_primitives_v1"
)
PRICE_CROSS_ABOVE_MA_IMPLEMENTATION = "style_rotation.v022.processing.price_cross_above_ma_v1"
AMIHUD_ILLIQUIDITY_IMPLEMENTATION = "style_rotation.v022.processing.amihud_illiquidity_v1"
CONTINUOUS_CROSS_SECTIONAL_SIGNAL_IMPLEMENTATION = (
    "style_rotation.v022.processing.continuous_cross_sectional_signal_v1"
)
LAGGED_RETURN_IMPLEMENTATION = "style_rotation.v022.processing.compat.lagged_return_v1"
MAXIMUM_DRAWDOWN_IMPLEMENTATION = "style_rotation.v022.processing.compat.maximum_drawdown_v1"
REALIZED_VOLATILITY_IMPLEMENTATION = (
    "style_rotation.v022.processing.compat.realized_volatility_v1"
)
DOWNSIDE_DEVIATION_IMPLEMENTATION = "style_rotation.v022.processing.compat.downside_deviation_v1"
RELATIVE_DOLLAR_VOLUME_IMPLEMENTATION = (
    "style_rotation.v022.processing.compat.relative_dollar_volume_v1"
)
RETURN_SKEWNESS_IMPLEMENTATION = (
    "style_rotation.v022.processing.compat.return_skewness_fisher_pearson_v1"
)
RETURN_EXCESS_KURTOSIS_IMPLEMENTATION = (
    "style_rotation.v022.processing.compat.return_excess_kurtosis_fisher_v1"
)
RSI_WILDER_IMPLEMENTATION = "style_rotation.v022.processing.compat.rsi_wilder_v1"
PPO_HISTOGRAM_IMPLEMENTATION = "style_rotation.v022.processing.compat.ppo_histogram_sma_seed_v1"
COMPAT_CONTINUOUS_IMPLEMENTATION = "style_rotation.v022.processing.compat.continuous_v1"
THRESHOLD_STATE_IMPLEMENTATION = "style_rotation.v022.processing.compat.threshold_state_v1"
CROSSOVER_EVENT_IMPLEMENTATION = "style_rotation.v022.processing.compat.crossover_event_v1"


@dataclass(frozen=True, slots=True)
class RepresentativeExecution:
    features: Mapping[str, Panel]
    aggregated_signal: Panel


@dataclass(frozen=True, slots=True)
class CatalogNodeExecution:
    implementation_key: str
    output_ports: Mapping[str, Panel]


def execute_catalog_node(
    implementation_key: str,
    *,
    parameters: Mapping[str, object],
    input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]],
) -> CatalogNodeExecution:
    """Execute one supported Catalog Node through its exact typed port boundary."""
    executor = CATALOG_NODE_EXECUTORS.get(implementation_key)
    if executor is None:
        legacy_key = implementation_key.replace(
            "style_rotation.runtime.", "style_rotation.v022.", 1
        )
        executor = CATALOG_NODE_EXECUTORS.get(legacy_key)
    if executor is None:
        raise ValueError(f"Unsupported v0.22 Processing implementation: {implementation_key}")
    return CatalogNodeExecution(
        implementation_key,
        executor(parameters, input_ports),
    )


CatalogNodeExecutor = Callable[
    [Mapping[str, object], Mapping[str, Mapping[PanelKey, Decimal | None]]],
    Mapping[str, Panel],
]


def _execute_total_return(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError(f"{TOTAL_RETURN_IMPLEMENTATION} requires only the close_adj input port")
    close = input_ports["close_adj"]
    if set(parameters) != {"window"}:
        raise ValueError("Total Return parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"total_return": total_return(close, window=window)}


def _execute_moving_average_ratio(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError(
            f"{MOVING_AVERAGE_RATIO_IMPLEMENTATION} requires only the close_adj input port"
        )
    close = input_ports["close_adj"]
    if set(parameters) != {"short_window", "long_window"}:
        raise ValueError("Moving-average parameters must contain short_window and long_window")
    short_window = _positive_int(parameters["short_window"], "short_window")
    long_window = _positive_int(parameters["long_window"], "long_window")
    if short_window > long_window:
        raise ValueError("short_window cannot exceed long_window")
    return {
        "ma_ratio": moving_average_ratio(close, short_window=short_window, long_window=long_window)
    }


def _execute_amihud_daily_primitives(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if parameters:
        raise ValueError("Amihud daily primitives do not accept parameters")
    if set(input_ports) != {"close_adj", "close_raw", "volume_raw"}:
        raise ValueError("Amihud daily primitives require close_adj, close_raw, and volume_raw")
    simple_return, dollar_volume, daily_price_impact = amihud_daily_primitives(
        input_ports["close_adj"],
        input_ports["close_raw"],
        input_ports["volume_raw"],
    )
    return {
        "simple_return": simple_return,
        "dollar_volume": dollar_volume,
        "daily_price_impact": daily_price_impact,
    }


def _execute_price_cross_above_ma(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"ma_ratio"}:
        raise ValueError("Price crossover requires only the ma_ratio input port")
    if set(parameters) != {"short_window", "long_window"}:
        raise ValueError("Price crossover parameters must contain short_window and long_window")
    short_window = _positive_int(parameters["short_window"], "short_window")
    long_window = _positive_int(parameters["long_window"], "long_window")
    if short_window > long_window:
        raise ValueError("short_window cannot exceed long_window")
    return {"event_score": price_cross_above_ma(input_ports["ma_ratio"])}


def _execute_amihud_illiquidity(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"daily_price_impact"}:
        raise ValueError("Amihud illiquidity requires only the daily_price_impact input port")
    if set(parameters) != {"window"}:
        raise ValueError("Amihud illiquidity parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"rolling_mean_impact": rolling_mean(input_ports["daily_price_impact"], window=window)}


def _execute_continuous_cross_sectional_signal(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"feature"}:
        raise ValueError("Continuous cross-sectional signal requires only feature")
    if set(parameters) != {"window", "direction"}:
        raise ValueError("Continuous signal parameters must contain window and direction")
    _positive_int(parameters["window"], "window")
    direction = parameters["direction"]
    if type(direction) is not int or direction not in {-1, 1}:
        raise ValueError("direction must be -1 or 1")
    return {
        "signal_score": cross_sectional_centered_rank(input_ports["feature"], direction=direction)
    }


def _execute_lagged_return(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Lagged return requires only the close_adj input port")
    if set(parameters) != {"long_window", "skip_window"}:
        raise ValueError("Lagged return parameters must contain long_window and skip_window")
    long_window = _positive_int(parameters["long_window"], "long_window")
    skip_window = _positive_int(parameters["skip_window"], "skip_window")
    if skip_window >= long_window:
        raise ValueError("skip_window must be smaller than long_window")
    return {
        "factor_value": lagged_return(
            input_ports["close_adj"],
            long_window=long_window,
            skip_window=skip_window,
        )
    }


def _execute_maximum_drawdown(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Maximum drawdown requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("Maximum drawdown parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"factor_value": maximum_drawdown(input_ports["close_adj"], window=window)}


def _execute_realized_volatility(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Realized volatility requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("Realized volatility parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    if window < 2:
        raise ValueError("Realized volatility window must contain at least two returns")
    return {"factor_value": realized_volatility(input_ports["close_adj"], window=window)}


def _execute_downside_deviation(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Downside deviation requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("Downside deviation parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"factor_value": downside_deviation(input_ports["close_adj"], window=window)}


def _execute_relative_dollar_volume(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_raw", "volume_raw"}:
        raise ValueError("Relative dollar volume requires close_raw and volume_raw input ports")
    if set(parameters) != {"window"}:
        raise ValueError("Relative dollar volume parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {
        "factor_value": relative_dollar_volume(
            input_ports["close_raw"], input_ports["volume_raw"], window=window
        )
    }


def _execute_return_skewness(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Return skewness requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("Return skewness parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"factor_value": return_skewness(input_ports["close_adj"], window=window)}


def _execute_return_excess_kurtosis(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("Return excess kurtosis requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("Return excess kurtosis parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"factor_value": return_excess_kurtosis(input_ports["close_adj"], window=window)}


def _execute_rsi_wilder(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("RSI requires only the close_adj input port")
    if set(parameters) != {"window"}:
        raise ValueError("RSI parameters must contain only window")
    window = _positive_int(parameters["window"], "window")
    return {"factor_value": rsi_wilder(input_ports["close_adj"], window=window)}


def _execute_ppo_histogram(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"close_adj"}:
        raise ValueError("PPO histogram requires only the close_adj input port")
    if set(parameters) != {"fast_window", "slow_window", "signal_window"}:
        raise ValueError("PPO parameters must contain fast_window, slow_window, and signal_window")
    fast_window = _positive_int(parameters["fast_window"], "fast_window")
    slow_window = _positive_int(parameters["slow_window"], "slow_window")
    signal_window = _positive_int(parameters["signal_window"], "signal_window")
    if fast_window >= slow_window:
        raise ValueError("PPO fast_window must be smaller than slow_window")
    return {
        "factor_value": ppo_histogram(
            input_ports["close_adj"],
            fast_window=fast_window,
            slow_window=slow_window,
            signal_window=signal_window,
        )
    }


def _execute_compat_continuous(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"feature"}:
        raise ValueError("Continuous signal requires only the feature input port")
    direction = _signal_parameters(parameters, require_rule=False)
    return {
        "signal_score": cross_sectional_centered_rank(input_ports["feature"], direction=direction)
    }


def _execute_threshold_state(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"feature"}:
        raise ValueError("Threshold state requires only the feature input port")
    _signal_parameters(parameters, require_rule=True)
    return {"state_score": threshold_state(input_ports["feature"], rule=parameters["rule"])}


def _execute_crossover_event(
    parameters: Mapping[str, object], input_ports: Mapping[str, Mapping[PanelKey, Decimal | None]]
) -> Mapping[str, Panel]:
    if set(input_ports) != {"feature"}:
        raise ValueError("Crossover event requires only the feature input port")
    _signal_parameters(parameters, require_rule=True)
    return {"event_score": crossover_event(input_ports["feature"], rule=parameters["rule"])}


CATALOG_NODE_EXECUTORS: Mapping[str, CatalogNodeExecutor] = {
    TOTAL_RETURN_IMPLEMENTATION: _execute_total_return,
    MOVING_AVERAGE_RATIO_IMPLEMENTATION: _execute_moving_average_ratio,
    AMIHUD_DAILY_PRIMITIVES_IMPLEMENTATION: _execute_amihud_daily_primitives,
    PRICE_CROSS_ABOVE_MA_IMPLEMENTATION: _execute_price_cross_above_ma,
    AMIHUD_ILLIQUIDITY_IMPLEMENTATION: _execute_amihud_illiquidity,
    CONTINUOUS_CROSS_SECTIONAL_SIGNAL_IMPLEMENTATION: _execute_continuous_cross_sectional_signal,
    LAGGED_RETURN_IMPLEMENTATION: _execute_lagged_return,
    MAXIMUM_DRAWDOWN_IMPLEMENTATION: _execute_maximum_drawdown,
    REALIZED_VOLATILITY_IMPLEMENTATION: _execute_realized_volatility,
    DOWNSIDE_DEVIATION_IMPLEMENTATION: _execute_downside_deviation,
    RELATIVE_DOLLAR_VOLUME_IMPLEMENTATION: _execute_relative_dollar_volume,
    RETURN_SKEWNESS_IMPLEMENTATION: _execute_return_skewness,
    RETURN_EXCESS_KURTOSIS_IMPLEMENTATION: _execute_return_excess_kurtosis,
    RSI_WILDER_IMPLEMENTATION: _execute_rsi_wilder,
    PPO_HISTOGRAM_IMPLEMENTATION: _execute_ppo_histogram,
    COMPAT_CONTINUOUS_IMPLEMENTATION: _execute_compat_continuous,
    THRESHOLD_STATE_IMPLEMENTATION: _execute_threshold_state,
    CROSSOVER_EVENT_IMPLEMENTATION: _execute_crossover_event,
}


def total_return(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    result: Panel = {}
    for rows in _by_asset(close).values():
        for index, (key, current) in enumerate(rows):
            previous = rows[index - window][1] if index >= window else None
            result[key] = _ratio_minus_one(current, previous)
    return result


def moving_average_ratio(
    close: Mapping[PanelKey, Decimal | None], *, short_window: int, long_window: int
) -> Panel:
    result: Panel = {}
    for rows in _by_asset(close).values():
        values = [value for _, value in rows]
        short_means = _complete_rolling_means(values, short_window)
        long_means = _complete_rolling_means(values, long_window)
        for index, (key, _) in enumerate(rows):
            result[key] = _ratio_minus_one(short_means[index], long_means[index])
    return result


def amihud_daily_primitives(
    adjusted_close: Mapping[PanelKey, Decimal | None],
    close_raw: Mapping[PanelKey, Decimal | None],
    volume_raw: Mapping[PanelKey, Decimal | None],
) -> tuple[Panel, Panel, Panel]:
    simple_return = total_return(adjusted_close, window=1)
    dollar_volume: Panel = {}
    daily_price_impact: Panel = {}
    for key in sorted(set(adjusted_close) | set(close_raw) | set(volume_raw)):
        close = close_raw.get(key)
        volume = volume_raw.get(key)
        traded = close * volume if close is not None and volume is not None else None
        dollar_volume[key] = traded
        daily_return = simple_return.get(key)
        daily_price_impact[key] = (
            abs(daily_return) / traded
            if daily_return is not None and traded is not None and traded != 0
            else None
        )
    return simple_return, dollar_volume, daily_price_impact


def price_cross_above_ma(ratio: Mapping[PanelKey, Decimal | None]) -> Panel:
    result: Panel = {}
    for rows in _by_asset(ratio).values():
        for index, (key, current) in enumerate(rows):
            previous = rows[index - 1][1] if index else None
            result[key] = (
                Decimal(1)
                if previous is not None and current is not None and previous <= 0 < current
                else Decimal(0)
                if previous is not None and current is not None
                else None
            )
    return result


def rolling_mean(values: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    result: Panel = {}
    for rows in _by_asset(values).values():
        ordered = [value for _, value in rows]
        means = _complete_rolling_means(ordered, window)
        for (key, _), mean in zip(rows, means, strict=True):
            result[key] = mean
    return result


def lagged_return(
    close: Mapping[PanelKey, Decimal | None],
    *,
    long_window: int,
    skip_window: int,
) -> Panel:
    if long_window <= 0 or skip_window <= 0:
        raise ValueError("long_window and skip_window must be positive")
    if skip_window >= long_window:
        raise ValueError("skip_window must be smaller than long_window")
    result: Panel = {}
    for rows in _by_asset(close).values():
        for index, (key, _) in enumerate(rows):
            numerator = rows[index - skip_window][1] if index >= long_window else None
            denominator = rows[index - long_window][1] if index >= long_window else None
            result[key] = _ratio_minus_one(numerator, denominator)
    return result


def maximum_drawdown(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window <= 0:
        raise ValueError("window must be positive")
    result: Panel = {}
    for rows in _by_asset(close).values():
        ordered = [value for _, value in rows]
        drawdowns = _rolling_maximum_drawdowns(ordered, window)
        for (key, _), drawdown in zip(rows, drawdowns, strict=True):
            result[key] = drawdown
    return result


DrawdownAggregate = tuple[Decimal, Decimal, Decimal]


def _combine_drawdown_aggregates(
    left: DrawdownAggregate | None, right: DrawdownAggregate | None
) -> DrawdownAggregate | None:
    if left is None:
        return right
    if right is None:
        return left
    left_maximum, left_minimum, left_drawdown = left
    right_maximum, right_minimum, right_drawdown = right
    cross_drawdown = Decimal(1) - right_minimum / left_maximum
    return (
        max(left_maximum, right_maximum),
        min(left_minimum, right_minimum),
        max(left_drawdown, right_drawdown, cross_drawdown),
    )


def _rolling_maximum_drawdowns(values: list[Decimal | None], window: int) -> list[Decimal | None]:
    front: list[tuple[Decimal, DrawdownAggregate]] = []
    back: list[tuple[Decimal, DrawdownAggregate]] = []
    result: list[Decimal | None] = [None] * len(values)
    missing_count = 0
    nonpositive_count = 0

    def enqueue(value: Decimal) -> None:
        single = (value, value, Decimal(0))
        aggregate = _combine_drawdown_aggregates(back[-1][1] if back else None, single)
        assert aggregate is not None
        back.append((value, aggregate))

    def dequeue() -> None:
        if not front:
            while back:
                value, _ = back.pop()
                single = (value, value, Decimal(0))
                aggregate = _combine_drawdown_aggregates(single, front[-1][1] if front else None)
                assert aggregate is not None
                front.append((value, aggregate))
        front.pop()

    for index, value in enumerate(values):
        if value is None:
            missing_count += 1
        elif value <= 0:
            nonpositive_count += 1
        else:
            enqueue(value)
        if index >= window:
            removed = values[index - window]
            if removed is None:
                missing_count -= 1
            elif removed <= 0:
                nonpositive_count -= 1
            else:
                dequeue()
        if index + 1 < window or missing_count:
            continue
        if nonpositive_count:
            result[index] = _maximum_drawdown_sample(values[index - window + 1 : index + 1])
            continue
        aggregate = _combine_drawdown_aggregates(
            front[-1][1] if front else None,
            back[-1][1] if back else None,
        )
        assert aggregate is not None
        result[index] = aggregate[2]
    return result


def _maximum_drawdown_sample(values: list[Decimal | None]) -> Decimal | None:
    peak: Decimal | None = None
    minimum = Decimal(0)
    for value in values:
        assert value is not None
        peak = value if peak is None else max(peak, value)
        if peak == 0:
            return None
        minimum = min(minimum, value / peak - 1)
    return abs(minimum)


def realized_volatility(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window < 2:
        raise ValueError("window must contain at least two returns")
    return _rolling_log_return_statistic(
        close,
        window=window,
        statistic="realized_volatility",
    )


def downside_deviation(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window <= 0:
        raise ValueError("window must be positive")
    return _rolling_log_return_statistic(
        close,
        window=window,
        statistic="downside_deviation",
    )


def _rolling_log_return_statistic(
    close: Mapping[PanelKey, Decimal | None],
    *,
    window: int,
    statistic: Literal[
        "realized_volatility",
        "downside_deviation",
        "return_skewness",
        "return_excess_kurtosis",
    ],
) -> Panel:
    result: Panel = {}
    for rows in _by_asset(close).values():
        returns: list[float | None] = []
        for index in range(1, len(rows)):
            current = rows[index][1]
            previous = rows[index - 1][1]
            returns.append(
                math.log(float(current / previous))
                if current is not None and previous is not None and current > 0 and previous > 0
                else None
            )
        totals = [0.0, 0.0, 0.0, 0.0]
        downside_square_sum = 0.0
        missing_count = 0
        for index, (key, _) in enumerate(rows):
            if index:
                added = returns[index - 1]
                if added is None:
                    missing_count += 1
                else:
                    square = added * added
                    totals[0] += added
                    totals[1] += square
                    totals[2] += square * added
                    totals[3] += square * square
                    downside_square_sum += min(added, 0.0) ** 2
            if index > window:
                removed = returns[index - window - 1]
                if removed is None:
                    missing_count -= 1
                else:
                    square = removed * removed
                    totals[0] -= removed
                    totals[1] -= square
                    totals[2] -= square * removed
                    totals[3] -= square * square
                    downside_square_sum -= min(removed, 0.0) ** 2
            if index < window:
                result[key] = None
                continue
            if missing_count:
                result[key] = None
                continue
            value = _rolling_return_statistic_value(
                totals,
                downside_square_sum=downside_square_sum,
                count=window,
                statistic=statistic,
            )
            result[key] = (
                Decimal(str(value)) if value is not None and math.isfinite(value) else None
            )
    return result


def _rolling_return_statistic_value(
    totals: list[float],
    *,
    downside_square_sum: float,
    count: int,
    statistic: Literal[
        "realized_volatility",
        "downside_deviation",
        "return_skewness",
        "return_excess_kurtosis",
    ],
) -> float | None:
    first, second, third, fourth = totals
    if statistic == "downside_deviation":
        return math.sqrt(max(0.0, 252 * downside_square_sum / count))
    mean = first / count
    centered_second = second - first * mean
    if statistic == "realized_volatility":
        variance = max(0.0, centered_second / (count - 1))
        return math.sqrt(variance) * math.sqrt(252)
    if centered_second <= 0.0:
        return None
    if statistic == "return_skewness":
        sample_stdev = math.sqrt(centered_second / (count - 1))
        centered_third = third - 3 * mean * second + 2 * count * mean**3
        standardized_cube_sum = centered_third / sample_stdev**3
        return count * standardized_cube_sum / ((count - 1) * (count - 2))
    centered_fourth = fourth - 4 * mean * third + 6 * mean * mean * second - 3 * count * mean**4
    population_second = centered_second / count
    biased_excess = centered_fourth / count / population_second**2 - 3
    return (count - 1) * ((count + 1) * biased_excess + 6) / ((count - 2) * (count - 3))


def relative_dollar_volume(
    close_raw: Mapping[PanelKey, Decimal | None],
    volume_raw: Mapping[PanelKey, Decimal | None],
    *,
    window: int,
) -> Panel:
    if window <= 0:
        raise ValueError("window must be positive")
    traded: Panel = {}
    for key in set(close_raw) | set(volume_raw):
        close = close_raw.get(key)
        volume = volume_raw.get(key)
        traded[key] = close * volume if close is not None and volume is not None else None
    result: Panel = {}
    for rows in _by_asset(traded).values():
        ordered = [value for _, value in rows]
        means = _complete_rolling_means(ordered, window)
        for index, (key, current) in enumerate(rows):
            average = means[index]
            result[key] = _ratio_minus_one(current, average)
    return result


def return_skewness(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window < 3:
        raise ValueError("window must contain at least three returns")

    return _rolling_log_return_statistic(close, window=window, statistic="return_skewness")


def return_excess_kurtosis(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window < 4:
        raise ValueError("window must contain at least four returns")

    return _rolling_log_return_statistic(close, window=window, statistic="return_excess_kurtosis")


def rsi_wilder(close: Mapping[PanelKey, Decimal | None], *, window: int) -> Panel:
    if window <= 0:
        raise ValueError("window must be positive")
    result: Panel = {}
    for rows in _by_asset(close).values():
        for key, _ in rows:
            result[key] = None
        if len(rows) <= window or any(value is None for _, value in rows):
            continue
        values = [value for _, value in rows if value is not None]
        changes = [values[index] - values[index - 1] for index in range(1, len(values))]
        gains = [max(change, Decimal(0)) for change in changes]
        losses = [max(-change, Decimal(0)) for change in changes]
        average_gain = sum(gains[:window], Decimal(0)) / Decimal(window)
        average_loss = sum(losses[:window], Decimal(0)) / Decimal(window)
        result[rows[window][0]] = _rsi_value(average_gain, average_loss)
        for index in range(window + 1, len(rows)):
            average_gain = (average_gain * Decimal(window - 1) + gains[index - 1]) / Decimal(window)
            average_loss = (average_loss * Decimal(window - 1) + losses[index - 1]) / Decimal(
                window
            )
            result[rows[index][0]] = _rsi_value(average_gain, average_loss)
    return result


def _rsi_value(average_gain: Decimal, average_loss: Decimal) -> Decimal:
    if average_loss == 0:
        return Decimal(100) if average_gain > 0 else Decimal(50)
    return Decimal(100) - Decimal(100) / (Decimal(1) + average_gain / average_loss)


def ppo_histogram(
    close: Mapping[PanelKey, Decimal | None],
    *,
    fast_window: int,
    slow_window: int,
    signal_window: int,
) -> Panel:
    if fast_window <= 0 or slow_window <= 0 or signal_window <= 0:
        raise ValueError("PPO windows must be positive")
    if fast_window >= slow_window:
        raise ValueError("PPO fast_window must be smaller than slow_window")
    result: Panel = {}
    for rows in _by_asset(close).values():
        for key, _ in rows:
            result[key] = None
        if any(value is None for _, value in rows):
            continue
        values = [float(value) for _, value in rows if value is not None]
        fast = _ema_sma_seed(values, fast_window)
        slow = _ema_sma_seed(values, slow_window)
        ppo: list[float | None] = [None] * len(values)
        for index in range(slow_window - 1, len(values)):
            fast_value = fast[index]
            slow_value = slow[index]
            if fast_value is not None and slow_value is not None and slow_value != 0.0:
                ppo[index] = 100 * (fast_value - slow_value) / slow_value
        start = slow_window - 1
        available = [value for value in ppo[start:] if value is not None]
        signals = _ema_sma_seed(available, signal_window)
        for relative_index, signal in enumerate(signals):
            absolute_index = start + relative_index
            ppo_value = ppo[absolute_index]
            if signal is not None and ppo_value is not None:
                result[rows[absolute_index][0]] = Decimal(str(ppo_value - signal))
    return result


def _ema_sma_seed(values: list[float], window: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if len(values) < window:
        return result
    ema = statistics.fmean(values[:window])
    result[window - 1] = ema
    alpha = 2 / (window + 1)
    for index in range(window, len(values)):
        ema = alpha * values[index] + (1 - alpha) * ema
        result[index] = ema
    return result


def threshold_state(values: Mapping[PanelKey, Decimal | None], *, rule: object) -> Panel:
    parsed = _threshold_rule(rule)
    operator, threshold, true_score, false_score = parsed
    result: Panel = {}
    for key, value in values.items():
        result[key] = (
            (true_score if _compare(value, operator, threshold) else false_score)
            if value is not None
            else None
        )
    return result


def crossover_event(values: Mapping[PanelKey, Decimal | None], *, rule: object) -> Panel:
    previous_operator, previous_threshold, current_operator, current_threshold, score = (
        _crossover_rule(rule)
    )
    result: Panel = {key: None for key in values}
    values_by_date: dict[date, dict[str, Decimal]] = defaultdict(dict)
    for (asset, session), value in values.items():
        if value is not None:
            values_by_date[session][asset] = value
    dates = sorted(values_by_date)
    for index in range(1, len(dates)):
        previous_values = values_by_date[dates[index - 1]]
        current_date = dates[index]
        for asset, current in values_by_date[current_date].items():
            previous = previous_values.get(asset)
            if previous is None or current is None:
                continue
            occurred = _compare(previous, previous_operator, previous_threshold) and _compare(
                current, current_operator, current_threshold
            )
            result[(asset, current_date)] = score if occurred else Decimal(0)
    return result


def _signal_parameters(parameters: Mapping[str, object], *, require_rule: bool) -> int:
    expected_rule = "rule" in parameters
    if expected_rule != require_rule or "direction" not in parameters:
        raise ValueError("Signal parameters have an invalid rule/direction shape")
    direction = parameters["direction"]
    if type(direction) is not int or direction not in {-1, 1}:
        raise ValueError("direction must be -1 or 1")
    for key, value in parameters.items():
        if key in {"direction", "rule"}:
            continue
        _positive_int(value, key)
    return direction


def _threshold_rule(
    rule: object,
) -> tuple[str, Decimal, Decimal, Decimal]:
    if not isinstance(rule, dict) or set(rule) != {
        "operator",
        "threshold",
        "true_score",
        "false_score",
    }:
        raise ValueError("Threshold state requires its exact frozen rule")
    operator = rule["operator"]
    if operator not in {">", ">=", "<", "<="}:
        raise ValueError("Unsupported threshold operator")
    return (
        str(operator),
        Decimal(str(rule["threshold"])),
        Decimal(str(rule["true_score"])),
        Decimal(str(rule["false_score"])),
    )


def _crossover_rule(
    rule: object,
) -> tuple[str, Decimal, str, Decimal, Decimal]:
    if not isinstance(rule, dict) or set(rule) != {
        "previous",
        "current",
        "event_score",
        "otherwise",
    }:
        raise ValueError("Crossover event requires its exact frozen rule")
    if rule["otherwise"] != "neutral":
        raise ValueError("Crossover non-events must be neutral")
    previous_operator, previous_threshold = _condition(str(rule["previous"]))
    current_operator, current_threshold = _condition(str(rule["current"]))
    return (
        previous_operator,
        previous_threshold,
        current_operator,
        current_threshold,
        Decimal(str(rule["event_score"])),
    )


def _condition(expression: str) -> tuple[str, Decimal]:
    for operator in (">=", "<=", ">", "<"):
        if expression.startswith(operator):
            try:
                return operator, Decimal(expression[len(operator) :])
            except Exception as error:
                raise ValueError("Invalid crossover threshold") from error
    raise ValueError("Unsupported crossover condition")


def _compare(value: Decimal, operator: str, threshold: Decimal) -> bool:
    if operator == ">":
        return value > threshold
    if operator == ">=":
        return value >= threshold
    if operator == "<":
        return value < threshold
    if operator == "<=":
        return value <= threshold
    raise ValueError("Unsupported comparison operator")


def cross_sectional_centered_rank(
    values: Mapping[PanelKey, Decimal | None], *, direction: int
) -> Panel:
    if direction not in {-1, 1}:
        raise ValueError("direction must be -1 or 1")
    grouped: dict[date, list[tuple[PanelKey, Decimal]]] = defaultdict(list)
    result: Panel = {key: None for key in values}
    for key, value in values.items():
        if value is not None:
            grouped[key[1]].append((key, value))
    for rows in grouped.values():
        ordered = sorted(rows, key=lambda item: (item[1], item[0][0]))
        count = len(ordered)
        if count == 1:
            result[ordered[0][0]] = Decimal(0).quantize(QUANTUM)
            continue
        for start, end in _tie_groups(ordered):
            average_rank = (Decimal(start + 1) + Decimal(end)) / Decimal(2)
            centered = Decimal(2) * (average_rank - 1) / Decimal(count - 1) - 1
            score = (centered * direction).quantize(QUANTUM, rounding=ROUND_HALF_EVEN)
            for index in range(start, end):
                result[ordered[index][0]] = score
    return result


def execute_representative_graph(
    *,
    adjusted_close: Mapping[PanelKey, Decimal | None],
    close_raw: Mapping[PanelKey, Decimal | None],
    volume_raw: Mapping[PanelKey, Decimal | None],
) -> RepresentativeExecution:
    return_120 = execute_catalog_node(
        TOTAL_RETURN_IMPLEMENTATION,
        parameters={"window": 120},
        input_ports={"close_adj": adjusted_close},
    ).output_ports["total_return"]
    ma_ratio = execute_catalog_node(
        MOVING_AVERAGE_RATIO_IMPLEMENTATION,
        parameters={"short_window": 1, "long_window": 200},
        input_ports={"close_adj": adjusted_close},
    ).output_ports["ma_ratio"]
    simple_return, dollar_volume, daily_impact = amihud_daily_primitives(
        adjusted_close, close_raw, volume_raw
    )
    crossover = price_cross_above_ma(ma_ratio)
    illiquidity = rolling_mean(daily_impact, window=20)
    continuation = cross_sectional_centered_rank(return_120, direction=1)
    liquidity_quality = cross_sectional_centered_rank(illiquidity, direction=-1)
    final_inputs = (continuation, crossover, liquidity_quality)
    aggregate: Panel = {
        key: flat_equal_weight_mean(tuple(panel.get(key) for panel in final_inputs))
        for key in sorted(set().union(*(panel.keys() for panel in final_inputs)))
    }
    features = {
        "total_return__w120": return_120,
        "moving_average_ratio__s1_l200": ma_ratio,
        "simple_return__amihud_daily": simple_return,
        "dollar_volume__close_times_volume": dollar_volume,
        "daily_price_impact__amihud": daily_impact,
        "price_cross_above_ma__s1_l200": crossover,
        "amihud_illiquidity__w20": illiquidity,
        "return_continuation__w120": continuation,
        "low_illiquidity_quality__w20": liquidity_quality,
    }
    return RepresentativeExecution(features, aggregate)


def _by_asset(
    values: Mapping[PanelKey, Decimal | None],
) -> dict[str, list[tuple[PanelKey, Decimal | None]]]:
    result: dict[str, list[tuple[PanelKey, Decimal | None]]] = defaultdict(list)
    for key, value in values.items():
        result[key[0]].append((key, value))
    for rows in result.values():
        rows.sort(key=lambda item: item[0][1])
    return result


def _complete_rolling_means(values: list[Decimal | None], window: int) -> list[Decimal | None]:
    if window <= 0:
        raise ValueError("window must be positive")
    result: list[Decimal | None] = [None] * len(values)
    total = Decimal(0)
    missing_count = 0
    divisor = Decimal(window)
    for index, value in enumerate(values):
        if value is None:
            missing_count += 1
        else:
            total += value
        if index >= window:
            removed = values[index - window]
            if removed is None:
                missing_count -= 1
            else:
                total -= removed
        if index + 1 >= window and missing_count == 0:
            result[index] = total / divisor
    return result


def _ratio_minus_one(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator - 1


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _tie_groups(rows: list[tuple[PanelKey, Decimal]]) -> Iterable[tuple[int, int]]:
    start = 0
    while start < len(rows):
        end = start + 1
        while end < len(rows) and rows[end][1] == rows[start][1]:
            end += 1
        yield start, end
        start = end
