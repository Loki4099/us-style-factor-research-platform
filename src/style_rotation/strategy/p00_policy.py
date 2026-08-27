from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from style_rotation.runtime.runtime_contract import (
    V022RuntimeContractError,
    V022RuntimeDataError,
)

P00State = Literal["NORMAL", "DEFENSE"]


@dataclass(frozen=True, slots=True)
class P00WeeklyScore:
    signal_date: date
    execution_date: date
    input_known_at: datetime
    risk_score: Decimal

    def __post_init__(self) -> None:
        if self.input_known_at.utcoffset() is None:
            raise V022RuntimeContractError(
                "p00_known_at_naive", "P00 score known-at must be timezone-aware"
            )
        if self.input_known_at.date() != self.signal_date:
            raise V022RuntimeContractError(
                "p00_signal_known_at_mismatch",
                "P00 score known-at must belong to its signal session",
            )
        if self.execution_date <= self.signal_date:
            raise V022RuntimeContractError(
                "p00_execution_not_forward",
                "P00 execution must occur after the signal session",
            )
        if not self.risk_score.is_finite():
            raise V022RuntimeDataError(
                "p00_score_nonfinite", "P00 risk score must be finite"
            )


@dataclass(frozen=True, slots=True)
class P00PolicyDecision:
    signal_date: date
    execution_date: date
    input_known_at: datetime
    risk_score: Decimal
    threshold_q75: Decimal
    risk_high: bool
    prior_state: P00State
    state: P00State
    transition_reason: Literal["risk_veto", "risk_clear", "normal_hold"]
    defense_age: int
    target_risk_budget: Decimal


def evaluate_p00_path(
    scores: Sequence[P00WeeklyScore],
    *,
    purge_scheduled_weeks: int = 13,
    threshold_quantile: Decimal = Decimal("0.75"),
) -> tuple[P00PolicyDecision, ...]:
    """Evaluate the frozen causal P00 state path on a weekly signal calendar.

    Each execution year freezes one linear q75 from every earlier scheduled
    score except the final purge window.  The current year's outcomes and the
    current score can never enter its threshold.
    """

    if purge_scheduled_weeks != 13 or threshold_quantile != Decimal("0.75"):
        raise V022RuntimeContractError(
            "p00_parameter_drift", "P00 requires q75 and a 13-week purge"
        )
    ordered = tuple(scores)
    if not ordered:
        raise V022RuntimeDataError("p00_scores_empty", "P00 has no weekly scores")
    if tuple(item.signal_date for item in ordered) != tuple(
        sorted({item.signal_date for item in ordered})
    ):
        raise V022RuntimeContractError(
            "p00_score_order_invalid", "P00 weekly scores must be unique and ordered"
        )
    if tuple(item.execution_date for item in ordered) != tuple(
        sorted({item.execution_date for item in ordered})
    ):
        raise V022RuntimeContractError(
            "p00_execution_order_invalid",
            "P00 execution sessions must be unique and ordered",
        )

    thresholds: dict[int, Decimal] = {}
    for year in sorted({item.execution_date.year for item in ordered}):
        first = next(
            index for index, item in enumerate(ordered) if item.execution_date.year == year
        )
        train_end = first - purge_scheduled_weeks
        if train_end <= 0:
            continue
        thresholds[year] = _linear_quantile(
            tuple(item.risk_score for item in ordered[:train_end]), threshold_quantile
        )

    state: P00State = "NORMAL"
    defense_age = 0
    decisions: list[P00PolicyDecision] = []
    for item in ordered:
        threshold = thresholds.get(item.execution_date.year)
        if threshold is None:
            continue
        risk_high = item.risk_score >= threshold
        prior = state
        if risk_high:
            state = "DEFENSE"
            defense_age = 1 if prior == "NORMAL" else defense_age + 1
            reason: Literal["risk_veto", "risk_clear", "normal_hold"] = "risk_veto"
        elif state == "DEFENSE":
            if defense_age < 1:
                raise V022RuntimeContractError(
                    "p00_minimum_defense_violated",
                    "P00 must remain defensive for at least one scheduled week",
                )
            state = "NORMAL"
            defense_age = 0
            reason = "risk_clear"
        else:
            defense_age = 0
            reason = "normal_hold"
        decisions.append(
            P00PolicyDecision(
                signal_date=item.signal_date,
                execution_date=item.execution_date,
                input_known_at=item.input_known_at,
                risk_score=item.risk_score,
                threshold_q75=threshold,
                risk_high=risk_high,
                prior_state=prior,
                state=state,
                transition_reason=reason,
                defense_age=defense_age,
                target_risk_budget=(
                    Decimal("0.5") if state == "DEFENSE" else Decimal(1)
                ),
            )
        )
    if not decisions:
        raise V022RuntimeDataError(
            "p00_threshold_history_insufficient",
            "P00 has no execution year with pre-purge threshold history",
        )
    return tuple(decisions)


def _linear_quantile(values: tuple[Decimal, ...], quantile: Decimal) -> Decimal:
    if not values:
        raise V022RuntimeDataError(
            "p00_threshold_history_empty", "P00 threshold history is empty"
        )
    ordered = tuple(sorted(values))
    position = quantile * Decimal(len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - Decimal(lower)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction
