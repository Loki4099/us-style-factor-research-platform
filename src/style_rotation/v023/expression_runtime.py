from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v023.contracts import ExpressionNode, FactorDefinition

type RuntimeValue = pd.Series | float


@dataclass(frozen=True, slots=True)
class EvaluationStats:
    unique_nodes: int
    cache_hits: int
    requested_outputs: int


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    outputs: dict[str, pd.Series]
    stats: EvaluationStats


class ExpressionRuntime:
    """Selected-output typed-AST evaluator with expression-level common subexpressions."""

    def __init__(self, inputs: Mapping[str, pd.Series]) -> None:
        self._inputs = {key: _validated_series(key, value) for key, value in inputs.items()}
        self._cache: dict[str, RuntimeValue] = {}
        self._cache_hits = 0

    def evaluate_definitions(
        self, definitions: tuple[FactorDefinition, ...]
    ) -> EvaluationResult:
        outputs: dict[str, pd.Series] = {}
        for definition in definitions:
            value = self.evaluate(definition.raw_expression)
            if not isinstance(value, pd.Series):
                raise ValueError(f"terminal expression is scalar: {definition.definition_id}")
            outputs[definition.definition_id] = value
        return EvaluationResult(
            outputs=outputs,
            stats=EvaluationStats(
                unique_nodes=len(self._cache),
                cache_hits=self._cache_hits,
                requested_outputs=len(definitions),
            ),
        )

    def evaluate(self, node: ExpressionNode) -> RuntimeValue:
        fingerprint = sha256_hexdigest(node.model_dump(mode="json"))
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
        if op == "CSRank":
            return _cross_sectional_rank(_series(args[0]), node.params)
        if op == "CSZScore":
            return _cross_sectional_zscore(_series(args[0]))
        if op == "SignedView":
            return _series(args[0]) * float(node.params.get("direction", 1))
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
