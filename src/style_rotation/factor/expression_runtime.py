from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import ExpressionNode, FactorDefinition

type RuntimeValue = pd.Series | float


@dataclass(frozen=True, slots=True)
class EvaluationStats:
    unique_nodes: int
    cache_hits: int
    requested_outputs: int
    requested_probe_outputs: int
    evaluated_rows: int
    input_series: int


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    outputs: dict[str, pd.Series]
    probe_outputs: dict[str, pd.Series]
    stats: EvaluationStats


class ExpressionRuntime:
    """Selected-output typed-AST evaluator with expression-level common subexpressions."""

    def __init__(self, inputs: Mapping[str, pd.Series]) -> None:
        self._inputs = {key: _validated_series(key, value) for key, value in inputs.items()}
        self._panel_index = self._inputs.get("close_adj", next(iter(self._inputs.values()))).index
        self._cache: dict[str, RuntimeValue] = {}
        self._fingerprints_by_object_id: dict[int, str] = {}
        self._cache_hits = 0

    def bind_input(self, key: str, value: pd.Series) -> None:
        """Add one derived field without rebuilding the runtime or discarding its DAG cache."""

        if key in self._inputs:
            raise ValueError(f"runtime input is already bound: {key}")
        self._inputs[key] = _validated_series(key, value)

    def evaluate_definitions(
        self,
        definitions: tuple[FactorDefinition, ...],
        *,
        selected_probe_nodes: Mapping[str, ExpressionNode] | None = None,
    ) -> EvaluationResult:
        outputs: dict[str, pd.Series] = {}
        for definition in definitions:
            value = self.evaluate(definition.raw_expression)
            if not isinstance(value, pd.Series):
                raise ValueError(f"terminal expression is scalar: {definition.definition_id}")
            outputs[definition.definition_id] = value
        probe_outputs: dict[str, pd.Series] = {}
        for semantic_node_fingerprint, node in (selected_probe_nodes or {}).items():
            if not semantic_node_fingerprint.strip():
                raise ValueError("probe semantic node fingerprint must be nonblank")
            value = self.evaluate(node)
            if not isinstance(value, pd.Series):
                raise ValueError(
                    f"probe expression is scalar: {semantic_node_fingerprint}"
                )
            probe_outputs[semantic_node_fingerprint] = value
        return EvaluationResult(
            outputs=outputs,
            probe_outputs=probe_outputs,
            stats=EvaluationStats(
                unique_nodes=len(self._cache),
                cache_hits=self._cache_hits,
                requested_outputs=len(definitions),
                requested_probe_outputs=len(probe_outputs),
                evaluated_rows=max(len(item) for item in self._inputs.values()),
                input_series=len(self._inputs),
            ),
        )

    def evaluate(self, node: ExpressionNode) -> RuntimeValue:
        object_id = id(node)
        fingerprint = self._fingerprints_by_object_id.get(object_id)
        if fingerprint is None:
            fingerprint = sha256_hexdigest(node.model_dump(mode="json"))
            self._fingerprints_by_object_id[object_id] = fingerprint
        cached = self._cache.get(fingerprint)
        if cached is not None:
            self._cache_hits += 1
            return cached
        value = self._dispatch(node)
        self._cache[fingerprint] = value
        return value

    def _dispatch(self, node: ExpressionNode) -> RuntimeValue:
        op = node.op
        if op == "Field":
            key = cast(str, node.params["field_key"])
            try:
                return self._inputs[key]
            except KeyError as error:
                raise ValueError(f"missing required field: {key}") from error
        if op == "Constant":
            return float(node.params["value"])

        args = tuple(self.evaluate(arg) for arg in node.args)
        if op == "TrueRange":
            high, low, previous = (_series(arg) for arg in args)
            spread = high - low
            result = np.maximum(
                spread, np.maximum((high - previous).abs(), (low - previous).abs())
            )
            return result.where(previous.notna(), spread)
        if op in {"Add", "Sub", "Mul", "Div", "SafeDiv", "Greater", "Less", "Gt", "Lt"}:
            return _binary(op, args[0], args[1], node.params)
        if op in {"Neg", "Abs", "Log", "Sqrt"}:
            return _unary(op, args[0])
        if op == "Pow":
            return _binary("Pow", args[0], args[1], node.params)
        if op == "Clip":
            return _clip(args[0], node.params)
        if op == "SessionRef":
            return _group_shift(_series(args[0]), int(node.params["sessions"]))
        if op == "SimpleReturn":
            series = _series(args[0])
            return series / _group_shift(series, int(node.params["sessions"])) - 1.0
        if op == "LogReturn":
            series = _series(args[0])
            with np.errstate(divide="ignore", invalid="ignore"):
                return np.log(series / _group_shift(series, int(node.params["sessions"])))
        if op in {
            "TsSum",
            "TsMean",
            "TsStd",
            "TsMax",
            "TsMin",
            "TsQuantile",
            "TsRank",
            "IdxMax",
            "IdxMin",
            "TsSkew",
            "TsExcessKurt",
        }:
            return _rolling_unary(op, _series(args[0]), node.params)
        if op == "TsCorr":
            return _rolling_corr(_series(args[0]), _series(args[1]), node.params)
        if op in {"Slope", "Rsquare", "Residual"}:
            return _rolling_regression(op, _series(args[0]), node.params)
        if op == "WilderRSI":
            return _wilder_rsi(_series(args[0]), node.params)
        if op == "MaximumDrawdown":
            return _maximum_drawdown(_series(args[0]), node.params)
        if op == "EMAWithSMASeed":
            return _ema_with_sma_seed(_series(args[0]), node.params)
        if op == "ReferenceAssetJoin":
            return _reference_asset_join(_series(args[0]), self._panel_index)
        if op == "RelativeLogReturn":
            return _relative_log_return(
                _series(args[0]), _series(args[1]), int(node.params["sessions"])
            )
        if op == "PublicationLag":
            return _group_shift(_series(args[0]), int(node.params["sessions"]))
        if op == "StalenessGate":
            return _staleness_gate(_series(args[0]), int(node.params["max_sessions"]))
        if op == "CrossSectionalDispersion":
            return _cross_sectional_dispersion(_series(args[0]), node.params)
        if op == "MeanPairwiseCorr":
            return _mean_pairwise_correlation(_series(args[0]), node.params)
        if op == "SameMonthSeasonalAggregate":
            return _same_month_seasonality(
                _series(args[0]), _series(args[1]), node.params
            )
        if op == "CompletedWeekResample":
            return _completed_week_returns(_series(args[0]), node.params)
        if op == "RollingMultivariateOLS" and node.params.get("method") == "frazzini_pedersen_beta":
            if len(args) != 4:
                raise ValueError("frazzini_pedersen_beta requires 3d and 1d stock/market returns")
            return _frazzini_pedersen_beta(
                *(_series(value) for value in args), params=node.params
            )
        if op == "RollingMultivariateOLS":
            return _rolling_market_regression_r2(
                _series(args[0]), _series(args[1]), node.params
            )
        if op == "NestedR2":
            restricted = _series(args[0])
            unrestricted = _series(args[1])
            return restricted / unrestricted.mask(unrestricted <= np.finfo(float).eps)
        if op == "CSRank":
            return _cross_sectional_rank(_series(args[0]), node.params)
        if op == "CSZScore":
            return _cross_sectional_zscore(_series(args[0]))
        if op == "SignedView":
            return _series(args[0]) * float(node.params.get("direction", 1))
        if op == "ThresholdState":
            return _threshold_state(_series(args[0]), node.params)
        if op == "CrossEvent":
            return _cross_event(_series(args[0]), node.params)
        raise ValueError(f"operator is registered but has no runtime implementation: {op}")


def _validated_series(key: str, value: pd.Series) -> pd.Series:
    if not isinstance(value, pd.Series):
        raise TypeError(f"input {key} must be a pandas Series")
    if not isinstance(value.index, pd.MultiIndex) or value.index.nlevels != 2:
        raise ValueError(f"input {key} index must be (asset_id, session_date)")
    if value.index.has_duplicates:
        raise ValueError(f"input {key} has duplicate asset/session rows")
    numeric = pd.to_numeric(value, errors="coerce").astype("float64")
    return numeric.sort_index()


def _series(value: RuntimeValue) -> pd.Series:
    if not isinstance(value, pd.Series):
        raise ValueError("operator requires a panel Series")
    return value


def _binary(
    op: str, left: RuntimeValue, right: RuntimeValue, params: Mapping[str, object]
) -> RuntimeValue:
    with np.errstate(divide="ignore", invalid="ignore"):
        if op == "Add":
            return left + right
        if op == "Sub":
            return left - right
        if op == "Mul":
            return left * right
        if op == "Div":
            return left / right
        if op == "SafeDiv":
            result = left / right
            if isinstance(result, pd.Series) and params.get("zero") == "missing":
                denominator = right if isinstance(right, pd.Series) else float(right)
                return result.mask(denominator == 0)
            return result
        if op == "Greater":
            return np.maximum(left, right)
        if op == "Less":
            return np.minimum(left, right)
        if op == "Gt":
            return left > right
        if op == "Lt":
            return left < right
        if op == "Pow":
            return left**right
    raise ValueError(f"unsupported binary operator: {op}")


def _unary(op: str, value: RuntimeValue) -> RuntimeValue:
    with np.errstate(divide="ignore", invalid="ignore"):
        if op == "Neg":
            return -value
        if op == "Abs":
            return np.abs(value)
        if op == "Log":
            return np.log(value)
        if op == "Sqrt":
            return np.sqrt(value)
    raise ValueError(f"unsupported unary operator: {op}")


def _clip(value: RuntimeValue, params: Mapping[str, object]) -> RuntimeValue:
    lower = cast(float | None, params.get("lower"))
    upper = cast(float | None, params.get("upper"))
    if isinstance(value, pd.Series):
        return value.clip(lower=lower, upper=upper)
    return float(np.clip(value, lower, upper))


def _group_shift(series: pd.Series, periods: int) -> pd.Series:
    return series.groupby(level=0, sort=False).shift(periods)


def _group_apply(series: pd.Series, function: Callable[[pd.Series], pd.Series]) -> pd.Series:
    pieces: list[pd.Series] = []
    for _asset, group in series.groupby(level=0, sort=False):
        local = pd.Series(group.to_numpy(dtype="float64"), index=pd.RangeIndex(len(group)))
        result = function(local)
        pieces.append(pd.Series(result.to_numpy(dtype="float64"), index=group.index))
    if not pieces:
        return pd.Series(index=series.index, dtype="float64")
    return pd.concat(pieces).reindex(series.index)


def _rolling_unary(op: str, series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    window = int(cast(int, params["window"]))
    min_periods = int(cast(int, params.get("min_periods", window)))

    def calculate(local: pd.Series) -> pd.Series:
        rolling = local.rolling(window, min_periods=min_periods)
        if op == "TsSum":
            return rolling.sum()
        if op == "TsMean":
            return rolling.mean()
        if op == "TsStd":
            return rolling.std(ddof=int(cast(int, params.get("ddof", 1))))
        if op == "TsMax":
            return rolling.max()
        if op == "TsMin":
            return rolling.min()
        if op == "TsQuantile":
            return rolling.quantile(
                float(cast(float, params["quantile"])),
                interpolation=str(params.get("interpolation", "linear")),
            )
        if op == "TsRank":
            return rolling.rank(method=str(params.get("tie_method", "average")), pct=True)
        if op == "IdxMax":
            return rolling.apply(lambda values: float(np.argmax(values) + 1), raw=True)
        if op == "IdxMin":
            return rolling.apply(lambda values: float(np.argmin(values) + 1), raw=True)
        if op == "TsSkew":
            return rolling.skew()
        if op == "TsExcessKurt":
            return rolling.kurt()
        raise ValueError(f"unsupported rolling operator: {op}")

    return _group_apply(series, calculate)


def _rolling_corr(
    left: pd.Series, right: pd.Series, params: Mapping[str, object]
) -> pd.Series:
    left, right = left.align(right, join="outer")
    window = int(cast(int, params["window"]))
    min_periods = int(cast(int, params.get("min_periods", 1)))
    pieces: list[pd.Series] = []
    for asset, left_group in left.groupby(level=0, sort=False):
        try:
            right_group = right.xs(asset, level=0, drop_level=False)
        except KeyError:
            pieces.append(pd.Series(np.nan, index=left_group.index, dtype="float64"))
            continue
        a = pd.Series(left_group.to_numpy(dtype="float64"), index=pd.RangeIndex(len(left_group)))
        b = pd.Series(
            right_group.reindex(left_group.index).to_numpy(dtype="float64"),
            index=a.index,
        )
        result = a.rolling(window, min_periods=min_periods).corr(b)
        close_to_constant = (
            a.rolling(window, min_periods=min_periods).std().pipe(np.isclose, 0, atol=2e-5)
            | b.rolling(window, min_periods=min_periods).std().pipe(np.isclose, 0, atol=2e-5)
        )
        result[close_to_constant] = np.nan
        pieces.append(pd.Series(result.to_numpy(), index=left_group.index))
    return pd.concat(pieces).reindex(left.index) if pieces else left.copy()


def _rolling_regression(
    op: str, series: pd.Series, params: Mapping[str, object]
) -> pd.Series:
    window = int(cast(int, params["window"]))
    min_periods = int(cast(int, params.get("min_periods", 1)))

    def calculate(local: pd.Series) -> pd.Series:
        positions = pd.Series(
            np.arange(1, len(local) + 1, dtype="float64"), index=local.index
        )
        valid = local.notna().astype("float64")
        y = local.fillna(0.0)
        x = positions * valid
        def rolling(value: pd.Series) -> pd.Series:
            return value.rolling(window, min_periods=1).sum()

        count = rolling(valid)
        x_sum = rolling(x)
        x2_sum = rolling(x * x)
        y_sum = rolling(y)
        y2_sum = rolling(y * y)
        xy_sum = rolling(x * y)
        x_denominator = count * x2_sum - x_sum * x_sum
        numerator = count * xy_sum - x_sum * y_sum
        slope = numerator / x_denominator
        insufficient = (count < max(min_periods, 2)) | (x_denominator == 0)
        slope = slope.mask(insufficient)
        if op == "Slope":
            return slope
        intercept = y_sum / count - slope * x_sum / count
        if op == "Residual":
            return (local - (slope * positions + intercept)).mask(insufficient)
        y_denominator = count * y2_sum - y_sum * y_sum
        result = (numerator * numerator) / (x_denominator * y_denominator)
        close_to_constant = np.isclose(
            local.rolling(window, min_periods=1).std(), 0, atol=2e-5
        )
        return result.mask(insufficient | close_to_constant)

    return _group_apply(series, calculate)


def _wilder_rsi(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    window = int(cast(int, params["window"]))
    if window <= 0:
        raise ValueError("WilderRSI window must be positive")

    def calculate(local: pd.Series) -> pd.Series:
        result = pd.Series(np.nan, index=local.index, dtype="float64")
        values = local.to_numpy(dtype="float64")
        if len(values) <= window or not np.isfinite(values).all():
            return result
        changes = np.diff(values)
        gains = np.maximum(changes, 0.0)
        losses = np.maximum(-changes, 0.0)
        average_gain = float(gains[:window].mean())
        average_loss = float(losses[:window].mean())
        result.iloc[window] = _rsi_value(average_gain, average_loss)
        for index in range(window + 1, len(values)):
            average_gain = (average_gain * (window - 1) + gains[index - 1]) / window
            average_loss = (average_loss * (window - 1) + losses[index - 1]) / window
            result.iloc[index] = _rsi_value(average_gain, average_loss)
        return result

    return _group_apply(series, calculate)


def _rsi_value(average_gain: float, average_loss: float) -> float:
    if average_loss == 0.0:
        return 100.0 if average_gain > 0.0 else 50.0
    return 100.0 - 100.0 / (1.0 + average_gain / average_loss)


type _DrawdownAggregate = tuple[float, float, float]


def _combine_drawdown(
    left: _DrawdownAggregate | None, right: _DrawdownAggregate | None
) -> _DrawdownAggregate | None:
    if left is None:
        return right
    if right is None:
        return left
    left_maximum, left_minimum, left_drawdown = left
    right_maximum, right_minimum, right_drawdown = right
    cross_drawdown = 1.0 - right_minimum / left_maximum
    return (
        max(left_maximum, right_maximum),
        min(left_minimum, right_minimum),
        max(left_drawdown, right_drawdown, cross_drawdown),
    )


def _maximum_drawdown(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    window = int(cast(int, params["window"]))
    min_periods = int(cast(int, params.get("min_periods", window)))
    if window <= 0 or min_periods != window:
        raise ValueError("MaximumDrawdown requires a positive complete window")

    def calculate(local: pd.Series) -> pd.Series:
        values = local.to_numpy(dtype="float64")
        result = np.full(len(values), np.nan, dtype="float64")
        front: list[tuple[float, _DrawdownAggregate]] = []
        back: list[tuple[float, _DrawdownAggregate]] = []
        invalid_count = 0

        def enqueue(value: float) -> None:
            aggregate = _combine_drawdown(
                back[-1][1] if back else None, (value, value, 0.0)
            )
            assert aggregate is not None
            back.append((value, aggregate))

        def dequeue() -> None:
            if not front:
                while back:
                    value, _ = back.pop()
                    aggregate = _combine_drawdown(
                        (value, value, 0.0), front[-1][1] if front else None
                    )
                    assert aggregate is not None
                    front.append((value, aggregate))
            front.pop()

        for index, value in enumerate(values):
            if not np.isfinite(value) or value <= 0.0:
                invalid_count += 1
            else:
                enqueue(float(value))
            if index >= window:
                removed = values[index - window]
                if not np.isfinite(removed) or removed <= 0.0:
                    invalid_count -= 1
                else:
                    dequeue()
            if index + 1 < window or invalid_count:
                continue
            aggregate = _combine_drawdown(
                front[-1][1] if front else None, back[-1][1] if back else None
            )
            assert aggregate is not None
            result[index] = aggregate[2]
        return pd.Series(result, index=local.index)

    return _group_apply(series, calculate)


def _ema_with_sma_seed(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    window = int(cast(int, params["window"]))
    if window <= 0:
        raise ValueError("EMAWithSMASeed window must be positive")

    def calculate(local: pd.Series) -> pd.Series:
        values = local.to_numpy(dtype="float64")
        result = np.full(len(values), np.nan, dtype="float64")
        finite_positions = np.flatnonzero(np.isfinite(values))
        if len(finite_positions) < window:
            return pd.Series(result, index=local.index)
        start = int(finite_positions[0])
        contiguous = values[start:]
        if not np.isfinite(contiguous).all() or len(contiguous) < window:
            return pd.Series(result, index=local.index)
        seed_position = start + window - 1
        ema = float(contiguous[:window].mean())
        result[seed_position] = ema
        alpha = 2.0 / (window + 1.0)
        for index in range(seed_position + 1, len(values)):
            ema = alpha * values[index] + (1.0 - alpha) * ema
            result[index] = ema
        return pd.Series(result, index=local.index)

    return _group_apply(series, calculate)


def _reference_asset_join(reference: pd.Series, panel_index: pd.MultiIndex) -> pd.Series:
    by_date = reference.groupby(level=1, sort=False).last()
    dates = panel_index.get_level_values(1)
    return pd.Series(
        by_date.reindex(dates).to_numpy(dtype="float64"),
        index=panel_index,
        dtype="float64",
    )


def _frazzini_pedersen_beta(
    stock_three_day: pd.Series,
    market_three_day: pd.Series,
    stock_daily: pd.Series,
    market_daily: pd.Series,
    *,
    params: Mapping[str, object],
) -> pd.Series:
    correlation_window = int(cast(int, params["correlation_window"]))
    volatility_window = int(cast(int, params["volatility_window"]))
    minimum_pairs = int(cast(int, params["min_periods"]))
    correlation = _rolling_corr(
        stock_three_day,
        market_three_day,
        {"window": correlation_window, "min_periods": minimum_pairs},
    )
    stock_volatility = _rolling_unary(
        "TsStd",
        stock_daily,
        {"window": volatility_window, "min_periods": volatility_window, "ddof": 1},
    )
    market_volatility = _rolling_unary(
        "TsStd",
        market_daily,
        {"window": volatility_window, "min_periods": volatility_window, "ddof": 1},
    )
    return correlation * stock_volatility / market_volatility.mask(market_volatility <= 0.0)


def _context_series(values: pd.Series, *, key: str = "__context__") -> pd.Series:
    dates = pd.DatetimeIndex(values.index, name="session_date")
    index = pd.MultiIndex.from_arrays(
        [np.repeat(key, len(dates)), dates], names=["asset_id", "session_date"]
    )
    return pd.Series(values.to_numpy(dtype="float64"), index=index, dtype="float64")


def _by_date(series: pd.Series) -> pd.Series:
    return series.groupby(level=1, sort=True).last()


def _relative_log_return(left: pd.Series, right: pd.Series, sessions: int) -> pd.Series:
    left_by_date, right_by_date = _by_date(left).align(_by_date(right), join="outer")
    relative = np.log(left_by_date / right_by_date)
    return _context_series(relative - relative.shift(sessions))


def _staleness_gate(series: pd.Series, maximum_sessions: int) -> pd.Series:
    if maximum_sessions < 0:
        raise ValueError("StalenessGate max_sessions must be non-negative")

    def fill(local: pd.Series) -> pd.Series:
        return local.ffill(limit=maximum_sessions)

    return _group_apply(series, fill)


def _cross_sectional_dispersion(
    series: pd.Series, params: Mapping[str, object]
) -> pd.Series:
    method = str(params.get("method", "std"))
    minimum_members = int(cast(int, params.get("minimum_members", 2)))

    def dispersion(group: pd.Series) -> float:
        valid = group.dropna()
        if len(valid) < minimum_members:
            return np.nan
        if method == "std":
            return float(valid.std(ddof=1))
        if method == "mad_normalized":
            median = float(valid.median())
            return 1.4826 * float((valid - median).abs().median())
        raise ValueError(f"unsupported dispersion method: {method}")

    values = series.groupby(level=1, sort=True).apply(dispersion)
    return _context_series(values)


def _mean_pairwise_correlation(
    series: pd.Series, params: Mapping[str, object]
) -> pd.Series:
    window = int(cast(int, params["window"]))
    min_periods = int(cast(int, params.get("min_periods", window)))
    minimum_names = int(cast(int, params.get("minimum_names", 2)))
    minimum_pairs = int(cast(int, params.get("minimum_pairs", 1)))
    panel = series.unstack(level=0).sort_index()
    output = pd.Series(np.nan, index=panel.index, dtype="float64")
    for end in range(len(panel)):
        start = max(0, end - window + 1)
        sample = panel.iloc[start : end + 1]
        complete = sample.loc[:, sample.notna().all(axis=0)]
        names = complete.shape[1]
        pairs = names * (names - 1) // 2
        if len(sample) < min_periods or names < minimum_names or pairs < minimum_pairs:
            continue
        matrix = complete.to_numpy(dtype="float64")
        standard_deviation = matrix.std(axis=0, ddof=1)
        if np.any(np.isclose(standard_deviation, 0.0)):
            continue
        standardized = (matrix - matrix.mean(axis=0)) / standard_deviation
        numerator = float(np.square(standardized.sum(axis=1)).sum() - names * (len(matrix) - 1))
        output.iloc[end] = numerator / ((len(matrix) - 1) * names * (names - 1))
    return _context_series(output)


def _same_month_seasonality(
    stock_close: pd.Series,
    market_close: pd.Series,
    params: Mapping[str, object],
) -> pd.Series:
    lags = tuple(int(value) - 1 for value in cast(list[int], params["lags_months"]))
    minimum = int(cast(int, params["min_observations"]))
    pieces: list[pd.Series] = []
    for asset, group in stock_close.groupby(level=0, sort=False):
        local = group.droplevel(0).sort_index()
        market = market_close.xs(asset).reindex(local.index)
        periods = local.index.to_period("M")
        month_end_close = local.groupby(periods).last()
        market_month_end = market.groupby(periods).last()
        excess = month_end_close.pct_change() - market_month_end.pct_change()
        observations = [excess.shift(lag) for lag in lags]
        count = sum(item.notna().astype("int16") for item in observations)
        total = sum(item.fillna(0.0) for item in observations)
        formation = (total / count.mask(count == 0)).mask(count < minimum)

        unique_periods = pd.Index(periods.unique())
        last_date_by_period = local.groupby(periods).apply(lambda item: item.index[-1])
        values = pd.Series(np.nan, index=local.index, dtype="float64")
        for index, session in enumerate(local.index):
            current_period = session.to_period("M")
            is_month_end = session == last_date_by_period.loc[current_period]
            formation_period = current_period if is_month_end else current_period - 1
            if formation_period in unique_periods:
                values.iloc[index] = formation.get(formation_period, np.nan)
        values.index = pd.MultiIndex.from_product(
            [[asset], values.index], names=stock_close.index.names
        )
        pieces.append(values)
    return pd.concat(pieces).reindex(stock_close.index) if pieces else stock_close.copy()


def _completed_week_returns(
    close: pd.Series, params: Mapping[str, object]
) -> pd.Series:
    if params.get("method") != "last_to_last_return":
        raise ValueError("CompletedWeekResample supports last_to_last_return only")
    pieces: list[pd.Series] = []
    for asset, group in close.groupby(level=0, sort=False):
        local = group.droplevel(0).sort_index()
        weeks = local.index.to_period("W-FRI")
        weekly_close = local.groupby(weeks).last()
        week_end_dates = local.groupby(weeks).apply(lambda item: item.index[-1])
        weekly_return = weekly_close.pct_change()
        sparse = pd.Series(
            weekly_return.to_numpy(dtype="float64"),
            index=pd.DatetimeIndex(week_end_dates.to_numpy()),
        )
        daily = sparse.reindex(local.index).ffill()
        daily.index = pd.MultiIndex.from_product(
            [[asset], daily.index], names=close.index.names
        )
        pieces.append(daily)
    return pd.concat(pieces).reindex(close.index) if pieces else close.copy()


def _rolling_market_regression_r2(
    stock_weekly: pd.Series,
    market_weekly: pd.Series,
    params: Mapping[str, object],
) -> pd.Series:
    window = int(cast(int, params["window"]))
    lags = tuple(int(value) for value in cast(list[int], params.get("lags", [0])))
    min_periods = int(cast(int, params["min_periods"]))
    pieces: list[pd.Series] = []
    for asset, group in stock_weekly.groupby(level=0, sort=False):
        stock_daily = group.droplevel(0).sort_index()
        market_daily = market_weekly.xs(asset).reindex(stock_daily.index)
        weeks = stock_daily.index.to_period("W-FRI")
        stock = stock_daily.groupby(weeks).last()
        market = market_daily.groupby(weeks).last()
        week_end_dates = stock_daily.groupby(weeks).apply(lambda item: item.index[-1])
        design = pd.concat(
            [market.shift(lag).rename(f"market_lag_{lag}") for lag in lags], axis=1
        )
        weekly_output = pd.Series(np.nan, index=stock.index, dtype="float64")
        for end in range(len(stock)):
            start = max(0, end - window + 1)
            y = stock.iloc[start : end + 1]
            x = design.iloc[start : end + 1]
            valid = y.notna() & x.notna().all(axis=1)
            if valid.sum() < min_periods:
                continue
            matrix = np.column_stack(
                [np.ones(int(valid.sum()), dtype="float64"), x.loc[valid].to_numpy()]
            )
            if np.linalg.matrix_rank(matrix) < matrix.shape[1]:
                continue
            response = y.loc[valid].to_numpy(dtype="float64")
            centered = response - response.mean()
            total_sum_squares = float(np.dot(centered, centered))
            if total_sum_squares <= np.finfo(float).eps:
                continue
            coefficients = np.linalg.lstsq(matrix, response, rcond=None)[0]
            residual = response - matrix @ coefficients
            r2 = 1.0 - float(np.dot(residual, residual)) / total_sum_squares
            weekly_output.iloc[end] = float(np.clip(r2, 0.0, 1.0))
        sparse = pd.Series(
            weekly_output.to_numpy(dtype="float64"),
            index=pd.DatetimeIndex(week_end_dates.to_numpy()),
        )
        daily = sparse.reindex(stock_daily.index).ffill()
        daily.index = pd.MultiIndex.from_product(
            [[asset], daily.index], names=stock_weekly.index.names
        )
        pieces.append(daily)
    return pd.concat(pieces).reindex(stock_weekly.index) if pieces else stock_weekly.copy()


def _cross_sectional_rank(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    direction = float(cast(float, params.get("direction", 1)))

    def rank(group: pd.Series) -> pd.Series:
        valid = group.dropna()
        result = pd.Series(np.nan, index=group.index, dtype="float64")
        if len(valid) == 1:
            result.loc[valid.index] = 0.0
        elif len(valid) > 1:
            ordinal = valid.rank(method="average")
            result.loc[valid.index] = 2.0 * (ordinal - 1.0) / (len(valid) - 1.0) - 1.0
        return result * direction

    return series.groupby(level=1, group_keys=False, sort=False).apply(rank).reindex(series.index)


def _cross_sectional_zscore(series: pd.Series) -> pd.Series:
    grouped = series.groupby(level=1, sort=False)
    mean = grouped.transform("mean")
    standard_deviation = grouped.transform("std")
    return (series - mean) / standard_deviation.mask(standard_deviation == 0)


def _compare_threshold(
    values: pd.Series, operator: str, threshold: float
) -> pd.Series:
    if operator == "gt":
        return values > threshold
    if operator == "gte":
        return values >= threshold
    if operator == "lt":
        return values < threshold
    if operator == "lte":
        return values <= threshold
    raise ValueError(f"unsupported threshold operator: {operator}")


def _threshold_state(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    operator = str(params["operator"])
    threshold = float(cast(float, params["threshold"]))
    true_score = float(cast(float, params.get("true_score", 1.0)))
    false_score = float(cast(float, params.get("false_score", 0.0)))
    state = _compare_threshold(series, operator, threshold)
    result = pd.Series(np.where(state, true_score, false_score), index=series.index)
    return result.mask(series.isna())


def _cross_event(series: pd.Series, params: Mapping[str, object]) -> pd.Series:
    previous = _group_shift(series, 1)
    previous_state = _compare_threshold(
        previous,
        str(params["previous_operator"]),
        float(cast(float, params["previous_threshold"])),
    )
    current_state = _compare_threshold(
        series,
        str(params["current_operator"]),
        float(cast(float, params["current_threshold"])),
    )
    event_score = float(cast(float, params.get("event_score", 1.0)))
    otherwise_score = float(cast(float, params.get("otherwise_score", 0.0)))
    result = pd.Series(
        np.where(previous_state & current_state, event_score, otherwise_score),
        index=series.index,
    )
    return result.mask(previous.isna() | series.isna())
