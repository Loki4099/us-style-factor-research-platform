"""Contract-limited v0.24 evaluation of one complete daily backtest path."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date
from time import perf_counter

import numpy as np
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.backtest_runtime import (
    BacktestRuntimeResult,
    InvestmentBacktestResult,
)
from style_rotation.experiment.run_context import ResolvedRunInputs

_TRADING_SESSIONS = 252.0
_CALENDAR_DAYS = 365.2425


class EvaluationRuntimeError(ValueError):
    """A backtest path cannot be evaluated under the frozen methodology."""


@dataclass(frozen=True, slots=True)
class EvaluationExecutionStats:
    window_count: int
    eligible_window_count: int
    risk_free_curve_reused: bool
    path_validation_seconds: float
    metric_seconds: float


@dataclass(frozen=True, slots=True)
class EvaluationRuntimeResult:
    evaluation_id: uuid.UUID
    evaluation_fingerprint: str
    backtest_result_id: uuid.UUID
    methodology_key: str
    windows: pd.DataFrame
    metrics: pd.DataFrame
    quality_status: str
    stats: EvaluationExecutionStats
    reused: bool = False


@dataclass(frozen=True, slots=True)
class _RateCurve:
    available_days: np.ndarray
    observation_days: np.ndarray
    annual_rate_percent: np.ndarray


class EvaluationRuntime:
    def __init__(self) -> None:
        self._cache: dict[str, EvaluationRuntimeResult] = {}
        self._rate_curves: dict[str, _RateCurve] = {}
        self._evaluation_keys_by_context: dict[str, set[str]] = {}
        self._rate_keys_by_context: dict[str, set[str]] = {}

    def evaluate(
        self,
        inputs: ResolvedRunInputs,
        backtest: BacktestRuntimeResult | InvestmentBacktestResult,
    ) -> EvaluationRuntimeResult:
        methods = current_research_method_registry()
        policy = methods.result_evaluation
        environment = methods.market_environment(
            inputs.context.market_execution_environment_key
        )
        if isinstance(backtest, InvestmentBacktestResult):
            if backtest.target_plan.run_context_id != inputs.context.run_context_id:
                raise EvaluationRuntimeError("evaluation_investment_context_mismatch")
            # Framework execution uses the investment environment's zero-return cash.
            defense_variant_key = "none"
        else:
            defense_variant_key = backtest.strategy.request.defense_variant_key
        reserve_policy = (
            None
            if defense_variant_key == "none"
            else methods.defense_allocation(defense_variant_key).reserve_balance
        )
        rate_role = (
            None if reserve_policy is None else reserve_policy.accrual_policy.dataset_role
        )
        rate_frame = inputs._frame_view(rate_role) if rate_role is not None else None
        identity = {
            "schema": "migratory_bird.result_evaluation.v0.24",
            "backtest_result_id": backtest.result_id,
            "backtest_result_fingerprint": backtest.result_fingerprint,
            "methodology_key": policy.methodology_key,
            "risk_free_dataset_revision_id": (
                inputs.context.binding(rate_role).dataset_revision_id
                if rate_role is not None
                else None
            ),
        }
        fingerprint = sha256_hexdigest(identity)
        context_id = inputs.context.run_context_id
        self._evaluation_keys_by_context.setdefault(context_id, set()).add(fingerprint)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(
                cached,
                reused=True,
                windows=cached.windows.copy(deep=True),
                metrics=cached.metrics.copy(deep=True),
            )
        rate_curve: _RateCurve | None = None
        rate_curve_reused = False
        if rate_role is not None:
            rate_key = str(inputs.context.binding(rate_role).dataset_revision_id)
            rate_curve = self._rate_curves.get(rate_key)
            rate_curve_reused = rate_curve is not None
            if rate_curve is None:
                if rate_frame is None:
                    raise EvaluationRuntimeError("evaluation_risk_free_binding_is_unavailable")
                if reserve_policy is None:
                    raise EvaluationRuntimeError(
                        "evaluation_reserve_policy_is_unavailable"
                    )
                rate_curve = _rate_curve(
                    rate_frame,
                    series_key=reserve_policy.accrual_policy.series_key,
                )
                self._rate_curves[rate_key] = rate_curve
            self._rate_keys_by_context.setdefault(context_id, set()).add(rate_key)
        path_started = perf_counter()
        path = _validated_path(backtest.daily_path)
        path_validation_seconds = perf_counter() - path_started
        window_rows: list[dict[str, object]] = []
        metric_rows: list[dict[str, object]] = []
        metric_started = perf_counter()
        for window in sorted(policy.windows, key=lambda item: item.ordinal):
            resolved = _resolve_window(
                path,
                window_key=window.window_key,
                trailing_years=window.trailing_calendar_years,
            )
            window_rows.append(resolved)
            if resolved["availability_status"] != "eligible":
                continue
            sliced, baseline_date = _slice_with_carry_in(
                path,
                start=resolved["resolved_start"],
                end=resolved["resolved_end"],
            )
            metrics = _metrics(
                sliced,
                baseline_date=baseline_date,
                rate_curve=rate_curve,
                constant_cash_nav=(
                    reserve_policy is None
                    and environment.uninvested_cash_policy_key
                    == "constant_nav_one_v1"
                ),
            )
            metric_rows.extend(
                {
                    "window_key": window.window_key,
                    "scope": scope,
                    "metric_key": key,
                    "value": value,
                    "reason_code": reason,
                    "observation_count": len(sliced),
                }
                for scope, key, value, reason in metrics
            )
        metric_seconds = perf_counter() - metric_started
        windows = pd.DataFrame(window_rows)
        metrics = pd.DataFrame(metric_rows)
        quality = "passed" if reserve_policy is None or rate_frame is not None else (
            "warning_risk_free_not_bound"
        )
        result = EvaluationRuntimeResult(
            evaluation_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:evaluation:{fingerprint}",
            ),
            evaluation_fingerprint=fingerprint,
            backtest_result_id=backtest.result_id,
            methodology_key=policy.methodology_key,
            windows=windows,
            metrics=metrics,
            quality_status=quality,
            stats=EvaluationExecutionStats(
                window_count=len(window_rows),
                eligible_window_count=sum(
                    item["availability_status"] == "eligible" for item in window_rows
                ),
                risk_free_curve_reused=rate_curve_reused,
                path_validation_seconds=path_validation_seconds,
                metric_seconds=metric_seconds,
            ),
        )
        self._cache[fingerprint] = result
        return replace(
            result,
            windows=result.windows.copy(deep=True),
            metrics=result.metrics.copy(deep=True),
        )

    def evict_run_context(self, run_context_id: str) -> bool:
        """Release result metrics and normalized rate axes owned by one task."""

        removed = False
        for key in self._evaluation_keys_by_context.pop(run_context_id, ()):
            removed = self._cache.pop(key, None) is not None or removed
        for key in self._rate_keys_by_context.pop(run_context_id, ()):
            removed = self._rate_curves.pop(key, None) is not None or removed
        return removed


def _validated_path(path: pd.DataFrame) -> pd.DataFrame:
    required = {"session_date", "gross_nav", "net_nav", "benchmark_nav"}
    if not required.issubset(path.columns):
        raise EvaluationRuntimeError("evaluation_backtest_path_schema_is_incomplete")
    frame = path.copy()
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    if frame.empty or frame["session_date"].duplicated().any():
        raise EvaluationRuntimeError("evaluation_backtest_path_is_empty_or_duplicated")
    frame = frame.sort_values("session_date", kind="mergesort").reset_index(drop=True)
    values = frame[["gross_nav", "net_nav", "benchmark_nav"]].to_numpy(dtype=np.float64)
    if not np.isfinite(values).all() or bool((values <= 0).any()):
        raise EvaluationRuntimeError("evaluation_backtest_nav_is_invalid")
    return frame


def _resolve_window(
    path: pd.DataFrame,
    *,
    window_key: str,
    trailing_years: int | None,
) -> dict[str, object]:
    start = path["session_date"].iloc[0]
    end = path["session_date"].iloc[-1]
    requested_start = start if trailing_years is None else _subtract_years(end, trailing_years)
    if requested_start < start:
        return {
            "window_key": window_key,
            "requested_start": requested_start,
            "requested_end": end,
            "resolved_start": None,
            "resolved_end": None,
            "availability_status": "excluded",
            "exclusion_reason": "insufficient_history",
        }
    eligible_dates = path.loc[path["session_date"].ge(requested_start), "session_date"]
    if eligible_dates.empty:
        raise EvaluationRuntimeError("evaluation_window_contains_no_sessions")
    return {
        "window_key": window_key,
        "requested_start": requested_start,
        "requested_end": end,
        "resolved_start": eligible_dates.iloc[0],
        "resolved_end": end,
        "availability_status": "eligible",
        "exclusion_reason": None,
    }


def _slice_with_carry_in(
    path: pd.DataFrame,
    *,
    start: object,
    end: object,
) -> tuple[pd.DataFrame, date]:
    if not isinstance(start, date) or not isinstance(end, date):
        raise EvaluationRuntimeError("evaluation_resolved_window_is_invalid")
    selected_index = path.index[path["session_date"].ge(start)]
    if selected_index.empty:
        raise EvaluationRuntimeError("evaluation_resolved_window_is_empty")
    first = int(selected_index[0])
    baseline_date = path["session_date"].iloc[first - 1] if first > 0 else start
    baseline = (
        path.loc[first - 1, ["gross_nav", "net_nav", "benchmark_nav"]].astype(float)
        if first > 0
        else pd.Series({"gross_nav": 1.0, "net_nav": 1.0, "benchmark_nav": 1.0})
    )
    sliced = path.loc[
        path["session_date"].between(start, end),
        ["session_date", "gross_nav", "net_nav", "benchmark_nav"],
    ].copy()
    for column in ("gross_nav", "net_nav", "benchmark_nav"):
        sliced[column] = sliced[column].astype(float) / float(baseline[column])
    return sliced.reset_index(drop=True), baseline_date


def _metrics(
    path: pd.DataFrame,
    *,
    baseline_date: date,
    rate_curve: _RateCurve | None,
    constant_cash_nav: bool = False,
) -> tuple[tuple[str, str, float | None, str | None], ...]:
    net_returns = _returns(path["net_nav"].to_numpy(dtype=np.float64))
    elapsed = (path["session_date"].iloc[-1] - baseline_date).days / _CALENDAR_DAYS
    strategy_cagr = _cagr(float(path["net_nav"].iloc[-1]), elapsed)
    benchmark_cagr = _cagr(float(path["benchmark_nav"].iloc[-1]), elapsed)
    drawdown = _maximum_drawdown(path["net_nav"].to_numpy(dtype=np.float64))
    risk_free, risk_free_reason = _risk_free_returns(
        path["session_date"],
        rate_curve,
        baseline_date=baseline_date,
        constant_cash_nav=constant_cash_nav,
    )
    if risk_free is None:
        sharpe = None
        sharpe_reason = risk_free_reason
    else:
        excess = net_returns - risk_free
        standard_deviation = float(np.std(excess, ddof=1)) if len(excess) > 1 else 0.0
        if standard_deviation == 0:
            sharpe = None
            sharpe_reason = "zero_excess_volatility"
        else:
            sharpe = float(np.mean(excess) / standard_deviation * np.sqrt(_TRADING_SESSIONS))
            sharpe_reason = None
    return (
        ("strategy", "cagr", strategy_cagr, None),
        ("benchmark", "cagr", benchmark_cagr, None),
        ("relative", "cagr_spread", strategy_cagr - benchmark_cagr, None),
        ("strategy", "sharpe_ratio", sharpe, sharpe_reason),
        ("strategy", "maximum_drawdown", drawdown, None),
    )


def _returns(nav: np.ndarray) -> np.ndarray:
    previous = np.concatenate(([1.0], nav[:-1]))
    return nav / previous - 1.0


def _cagr(terminal_nav: float, elapsed_years: float) -> float:
    if elapsed_years <= 0:
        raise EvaluationRuntimeError("evaluation_elapsed_years_are_not_positive")
    return float(terminal_nav ** (1.0 / elapsed_years) - 1.0)


def _maximum_drawdown(nav: np.ndarray) -> float:
    wealth = np.concatenate(([1.0], nav))
    peaks = np.maximum.accumulate(wealth)
    return float(np.min(wealth / peaks - 1.0))


def _rate_curve(frame: pd.DataFrame, *, series_key: str) -> _RateCurve:
    required = {"series_key", "observation_date", "available_date", "annual_rate_percent"}
    if not required.issubset(frame.columns):
        raise EvaluationRuntimeError("evaluation_risk_free_schema_is_incomplete")
    rates = frame.loc[
        frame["series_key"].astype(str).eq(series_key),
        ["observation_date", "available_date", "annual_rate_percent"],
    ].copy()
    rates["observation_date"] = pd.to_datetime(
        rates["observation_date"], errors="raise"
    ).dt.normalize()
    rates["available_date"] = pd.to_datetime(
        rates["available_date"], errors="raise"
    ).dt.normalize()
    rates["annual_rate_percent"] = pd.to_numeric(
        rates["annual_rate_percent"], errors="coerce"
    )
    rates = rates.dropna(subset=["annual_rate_percent"]).sort_values(
        ["available_date", "observation_date"], kind="mergesort"
    )
    return _RateCurve(
        available_days=rates["available_date"]
        .to_numpy(dtype="datetime64[D]")
        .astype(np.int64),
        observation_days=rates["observation_date"]
        .to_numpy(dtype="datetime64[D]")
        .astype(np.int64),
        annual_rate_percent=rates["annual_rate_percent"].to_numpy(dtype=np.float64),
    )


def _risk_free_returns(
    sessions: pd.Series,
    curve: _RateCurve | None,
    *,
    baseline_date: date,
    constant_cash_nav: bool = False,
) -> tuple[np.ndarray | None, str | None]:
    if curve is None:
        if constant_cash_nav:
            return np.zeros(len(sessions), dtype=np.float64), None
        return None, "risk_free_dataset_not_bound"
    if not len(curve.available_days):
        return None, "risk_free_observation_not_available"
    interval_ends = pd.to_datetime(sessions, errors="raise").to_numpy(
        dtype="datetime64[D]"
    ).astype(np.int64)
    if not len(interval_ends):
        return np.array([], dtype=np.float64), None
    baseline_day = int(np.datetime64(baseline_date, "D").astype(np.int64))
    interval_starts = np.concatenate(
        (np.array([baseline_day], dtype=np.int64), interval_ends[:-1])
    )
    calendar_days = interval_ends - interval_starts
    if bool((calendar_days < 0).any()):
        raise EvaluationRuntimeError("evaluation_risk_free_intervals_are_invalid")
    rate_indices = np.searchsorted(
        curve.available_days,
        interval_starts,
        side="right",
    ) - 1
    if bool((rate_indices < 0).any()):
        return None, "risk_free_observation_not_available"
    staleness_days = interval_starts - curve.available_days[rate_indices]
    if bool((staleness_days > 10).any()):
        raise EvaluationRuntimeError("evaluation_risk_free_rate_is_stale")
    values = (
        curve.annual_rate_percent[rate_indices]
        / 100.0
        * calendar_days.astype(np.float64)
        / 365.0
    )
    if not np.isfinite(values).all():
        raise EvaluationRuntimeError("evaluation_risk_free_return_is_invalid")
    return values, None


def _subtract_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, month=2, day=28)


__all__ = [
    "EvaluationExecutionStats",
    "EvaluationRuntime",
    "EvaluationRuntimeError",
    "EvaluationRuntimeResult",
]
