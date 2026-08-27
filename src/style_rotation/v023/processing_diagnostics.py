from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest

Frequency = Literal["weekly", "monthly"]
MetricFamily = Literal["continuous", "event", "na"]
Direction = Literal[-1, 1]


@dataclass(frozen=True, slots=True)
class ProcessingNodeDiagnosticPeriod:
    decision_date: date
    expected_count: int
    observed_count: int
    coverage_ratio: float
    rank_ic: float | None
    rank_ic_reason_code: str | None
    top_bottom_return_spread: float | None
    activity_rate: float | None
    conditional_return: float | None


@dataclass(frozen=True, slots=True)
class ProcessingNodeDiagnosticSummary:
    node_fingerprint: str
    metric_family: MetricFamily
    eligible: bool
    reason_code: str | None
    expected_count: int
    observed_count: int
    coverage_ratio: float
    missing_rate: float
    constant_period_rate: float
    value_mean: float | None
    value_std: float | None
    value_skewness: float | None
    value_excess_kurtosis: float | None
    mean_rank_ic: float | None
    median_rank_ic: float | None
    positive_ic_ratio: float | None
    ic_information_ratio: float | None
    direction_adjusted_mean_rank_ic: float | None
    mean_top_bottom_return_spread: float | None
    activity_rate: float | None
    mean_conditional_return: float | None
    periods: tuple[ProcessingNodeDiagnosticPeriod, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


@dataclass(frozen=True, slots=True)
class ProcessingEdgeDiagnostic:
    parent_fingerprint: str
    child_fingerprint: str
    common_observation_count: int
    coverage_delta: float
    input_output_spearman: float | None
    raw_mean_ic_delta: float | None
    note: str = "descriptive_change_not_causal_contribution"


def calculate_processing_node_diagnostic(
    *,
    node_fingerprint: str,
    values: pd.Series,
    forward_returns: pd.Series,
    candidate_mask: pd.Series,
    frequency: Frequency,
    metric_family: Literal["continuous", "event"],
    direction: Direction | None = None,
    context_constant_across_assets: bool = False,
) -> ProcessingNodeDiagnosticSummary:
    _validate_panel(values, "node values")
    _validate_panel(forward_returns, "forward returns")
    _validate_panel(candidate_mask, "candidate mask")
    if frequency not in {"weekly", "monthly"}:
        raise ValueError("processing diagnostic frequency is invalid")
    eligible_index = candidate_mask.fillna(False).astype(bool)
    eligible_index = eligible_index[eligible_index].index
    expected = len(eligible_index)
    if expected == 0:
        raise ValueError("processing diagnostic candidate mask is empty")
    selected_values = pd.to_numeric(values.reindex(eligible_index), errors="coerce")
    selected_returns = pd.to_numeric(
        forward_returns.reindex(eligible_index), errors="coerce"
    )
    if context_constant_across_assets:
        return _na_summary(
            node_fingerprint,
            expected,
            int(selected_values.notna().sum()),
            "context_constant_across_assets",
        )
    periods = tuple(
        _calculate_period(
            decision_date=pd.Timestamp(session).date(),
            values=selected_values.xs(session, level="session_date"),
            returns=selected_returns.xs(session, level="session_date"),
            metric_family=metric_family,
        )
        for session in sorted(
            set(eligible_index.get_level_values("session_date"))
        )
    )
    observed_values = selected_values.dropna().astype("float64")
    observed = len(observed_values)
    constant_rate = sum(
        item.rank_ic_reason_code == "constant_node_cross_section" for item in periods
    ) / len(periods)
    rank_ics = [item.rank_ic for item in periods if item.rank_ic is not None]
    spreads = [
        item.top_bottom_return_spread
        for item in periods
        if item.top_bottom_return_spread is not None
    ]
    activity_rates = [item.activity_rate for item in periods if item.activity_rate is not None]
    conditional_returns = [
        item.conditional_return
        for item in periods
        if item.conditional_return is not None
    ]
    mean_ic = statistics.fmean(rank_ics) if rank_ics else None
    ic_deviation = statistics.stdev(rank_ics) if len(rank_ics) > 1 else None
    annualizer = math.sqrt(52 if frequency == "weekly" else 12)
    values_list = observed_values.tolist()
    reason = None
    if observed == 0:
        reason = "no_observed_values"
    elif metric_family == "continuous" and not rank_ics:
        reason = "rank_ic_unavailable"
    information_ratio = None
    if mean_ic is not None and ic_deviation is not None and ic_deviation != 0:
        information_ratio = mean_ic / ic_deviation * annualizer
    return ProcessingNodeDiagnosticSummary(
        node_fingerprint=node_fingerprint,
        metric_family=metric_family,
        eligible=True,
        reason_code=reason,
        expected_count=expected,
        observed_count=observed,
        coverage_ratio=observed / expected,
        missing_rate=(expected - observed) / expected,
        constant_period_rate=constant_rate,
        value_mean=statistics.fmean(values_list) if values_list else None,
        value_std=statistics.stdev(values_list) if len(values_list) > 1 else None,
        value_skewness=_sample_skewness(values_list),
        value_excess_kurtosis=_sample_excess_kurtosis(values_list),
        mean_rank_ic=mean_ic,
        median_rank_ic=statistics.median(rank_ics) if rank_ics else None,
        positive_ic_ratio=(
            sum(value > 0 for value in rank_ics) / len(rank_ics) if rank_ics else None
        ),
        ic_information_ratio=information_ratio,
        direction_adjusted_mean_rank_ic=(
            mean_ic * direction if mean_ic is not None and direction is not None else None
        ),
        mean_top_bottom_return_spread=(statistics.fmean(spreads) if spreads else None),
        activity_rate=(statistics.fmean(activity_rates) if activity_rates else None),
        mean_conditional_return=(
            statistics.fmean(conditional_returns) if conditional_returns else None
        ),
        periods=periods,
    )


def calculate_processing_edge_diagnostic(
    *,
    parent_fingerprint: str,
    child_fingerprint: str,
    parent_values: pd.Series,
    child_values: pd.Series,
    parent_summary: ProcessingNodeDiagnosticSummary,
    child_summary: ProcessingNodeDiagnosticSummary,
) -> ProcessingEdgeDiagnostic:
    _validate_panel(parent_values, "parent values")
    _validate_panel(child_values, "child values")
    common = pd.concat(
        [parent_values.rename("parent"), child_values.rename("child")], axis=1
    ).dropna()
    correlation = (
        float(common["parent"].corr(common["child"], method="spearman"))
        if len(common) >= 3
        else None
    )
    if correlation is not None and not math.isfinite(correlation):
        correlation = None
    delta = None
    if parent_summary.mean_rank_ic is not None and child_summary.mean_rank_ic is not None:
        delta = child_summary.mean_rank_ic - parent_summary.mean_rank_ic
    return ProcessingEdgeDiagnostic(
        parent_fingerprint=parent_fingerprint,
        child_fingerprint=child_fingerprint,
        common_observation_count=len(common),
        coverage_delta=child_summary.coverage_ratio - parent_summary.coverage_ratio,
        input_output_spearman=correlation,
        raw_mean_ic_delta=delta,
    )


def _calculate_period(
    *,
    decision_date: date,
    values: pd.Series,
    returns: pd.Series,
    metric_family: Literal["continuous", "event"],
) -> ProcessingNodeDiagnosticPeriod:
    expected = len(values)
    observed = int(values.notna().sum())
    joined = pd.concat([values.rename("value"), returns.rename("target")], axis=1).dropna()
    rank_ic = None
    reason = None
    spread = None
    activity_rate = None
    conditional_return = None
    if metric_family == "event":
        active = joined["value"].astype(bool)
        activity_rate = float(active.mean()) if len(active) else None
        conditional_return = (
            float(joined.loc[active, "target"].mean()) if bool(active.any()) else None
        )
    elif len(joined) < 3:
        reason = "insufficient_cross_section"
    elif joined["value"].nunique() < 2:
        reason = "constant_node_cross_section"
    elif joined["target"].nunique() < 2:
        reason = "constant_target_cross_section"
    else:
        rank_ic = float(joined["value"].corr(joined["target"], method="spearman"))
        ordered = joined.sort_values(["value"], kind="mergesort")
        bucket = max(1, len(ordered) // 5)
        spread = float(
            ordered.iloc[-bucket:]["target"].mean()
            - ordered.iloc[:bucket]["target"].mean()
        )
    return ProcessingNodeDiagnosticPeriod(
        decision_date=decision_date,
        expected_count=expected,
        observed_count=observed,
        coverage_ratio=observed / expected if expected else 0.0,
        rank_ic=rank_ic,
        rank_ic_reason_code=reason,
        top_bottom_return_spread=spread,
        activity_rate=activity_rate,
        conditional_return=conditional_return,
    )


def _na_summary(
    node_fingerprint: str, expected: int, observed: int, reason: str
) -> ProcessingNodeDiagnosticSummary:
    return ProcessingNodeDiagnosticSummary(
        node_fingerprint=node_fingerprint,
        metric_family="na",
        eligible=False,
        reason_code=reason,
        expected_count=expected,
        observed_count=observed,
        coverage_ratio=observed / expected,
        missing_rate=(expected - observed) / expected,
        constant_period_rate=1.0,
        value_mean=None,
        value_std=None,
        value_skewness=None,
        value_excess_kurtosis=None,
        mean_rank_ic=None,
        median_rank_ic=None,
        positive_ic_ratio=None,
        ic_information_ratio=None,
        direction_adjusted_mean_rank_ic=None,
        mean_top_bottom_return_spread=None,
        activity_rate=None,
        mean_conditional_return=None,
        periods=(),
    )


def _validate_panel(values: pd.Series, label: str) -> None:
    if not isinstance(values.index, pd.MultiIndex) or tuple(values.index.names) != (
        "asset_id",
        "session_date",
    ):
        raise ValueError(f"{label} must use asset_id/session_date index")
    if values.index.has_duplicates:
        raise ValueError(f"{label} contains duplicate observations")


def _sample_skewness(values: list[float]) -> float | None:
    if len(values) < 3:
        return None
    deviation = statistics.stdev(values)
    if deviation == 0:
        return None
    mean = statistics.fmean(values)
    count = len(values)
    return count / ((count - 1) * (count - 2)) * sum(
        ((item - mean) / deviation) ** 3 for item in values
    )


def _sample_excess_kurtosis(values: list[float]) -> float | None:
    if len(values) < 4:
        return None
    deviation = statistics.stdev(values)
    if deviation == 0:
        return None
    mean = statistics.fmean(values)
    count = len(values)
    fourth = sum(((item - mean) / deviation) ** 4 for item in values)
    return (
        count * (count + 1) / ((count - 1) * (count - 2) * (count - 3)) * fourth
        - 3 * (count - 1) ** 2 / ((count - 2) * (count - 3))
    )
