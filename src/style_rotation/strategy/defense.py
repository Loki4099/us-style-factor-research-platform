"""Causal v0.24 RSP/SPY 63-session relative-strength defense."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.schedule import DecisionSchedule

DEFENSE_VARIANT_KEY: Literal["rsp_spy63_relative_strength_defense"] = (
    "rsp_spy63_relative_strength_defense"
)
SOURCE_FACTOR_DEFINITION_ID: Literal["context.RSP_SPY_REL_LOGRET_63"] = (
    "context.RSP_SPY_REL_LOGRET_63"
)
DefenseState = Literal["NORMAL", "DEFENSE"]


class RelativeStrengthDefenseError(ValueError):
    """The defense path cannot be computed from its exact causal inputs."""


@dataclass(frozen=True, slots=True)
class RelativeStrengthWeeklyScore:
    signal_date: date
    execution_date: date
    input_known_at: datetime
    risk_score: Decimal

    def __post_init__(self) -> None:
        if self.input_known_at.utcoffset() is None:
            raise RelativeStrengthDefenseError("defense_known_at_is_naive")
        if self.execution_date <= self.signal_date:
            raise RelativeStrengthDefenseError("defense_execution_does_not_follow_signal")
        if not self.risk_score.is_finite():
            raise RelativeStrengthDefenseError("defense_score_is_nonfinite")


@dataclass(frozen=True, slots=True)
class RelativeStrengthDefenseDecision:
    signal_date: date
    execution_date: date
    input_known_at: datetime
    risk_score: Decimal
    threshold_q75: Decimal
    risk_high: bool
    prior_state: DefenseState
    state: DefenseState
    transition_reason: Literal["risk_veto", "risk_clear", "normal_hold"]
    defense_age: int
    target_risk_budget: Decimal


@dataclass(frozen=True, slots=True)
class RelativeStrengthDefenseResult:
    defense_variant_key: Literal["rsp_spy63_relative_strength_defense"]
    source_factor_definition_id: Literal["context.RSP_SPY_REL_LOGRET_63"]
    source_factor_materialization_id: str
    weekly_schedule_id: str
    result_fingerprint: str
    decisions: tuple[RelativeStrengthDefenseDecision, ...]


def evaluate_relative_strength_path(
    scores: Sequence[RelativeStrengthWeeklyScore],
    *,
    purge_scheduled_weeks: int = 13,
    threshold_quantile: Decimal = Decimal("0.75"),
) -> tuple[RelativeStrengthDefenseDecision, ...]:
    """Evaluate annual expanding q75 using only pre-year, pre-purge scores."""

    if purge_scheduled_weeks != 13 or threshold_quantile != Decimal("0.75"):
        raise RelativeStrengthDefenseError("defense_parameter_drift")
    ordered = tuple(scores)
    if not ordered:
        raise RelativeStrengthDefenseError("defense_scores_are_empty")
    signal_dates = tuple(item.signal_date for item in ordered)
    execution_dates = tuple(item.execution_date for item in ordered)
    if signal_dates != tuple(sorted(set(signal_dates))):
        raise RelativeStrengthDefenseError("defense_signal_sessions_are_not_unique_sorted")
    if execution_dates != tuple(sorted(set(execution_dates))):
        raise RelativeStrengthDefenseError("defense_execution_sessions_are_not_unique_sorted")

    thresholds: dict[int, Decimal] = {}
    for year in sorted({item.execution_date.year for item in ordered}):
        first = next(
            index for index, item in enumerate(ordered) if item.execution_date.year == year
        )
        train_end = first - purge_scheduled_weeks
        if train_end > 0:
            thresholds[year] = _linear_quantile(
                tuple(item.risk_score for item in ordered[:train_end]),
                threshold_quantile,
            )

    state: DefenseState = "NORMAL"
    defense_age = 0
    decisions: list[RelativeStrengthDefenseDecision] = []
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
            state = "NORMAL"
            defense_age = 0
            reason = "risk_clear"
        else:
            defense_age = 0
            reason = "normal_hold"
        decisions.append(
            RelativeStrengthDefenseDecision(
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
                target_risk_budget=Decimal("0.5") if state == "DEFENSE" else Decimal(1),
            )
        )
    if not decisions:
        raise RelativeStrengthDefenseError("defense_threshold_history_is_insufficient")
    return tuple(decisions)


def build_relative_strength_defense(
    factor_context: pd.DataFrame,
    weekly_schedule: DecisionSchedule,
    *,
    source_factor_materialization_id: str,
) -> RelativeStrengthDefenseResult:
    """Sample the existing context Factor; never recompute RSP/SPY prices here."""

    if weekly_schedule.schedule_key != "weekly":
        raise RelativeStrengthDefenseError("defense_requires_weekly_schedule")
    required = {"factor_definition_id", "session_date", "value", "missing_reason", "known_at"}
    if not required.issubset(factor_context.columns):
        raise RelativeStrengthDefenseError("defense_factor_schema_is_incomplete")
    frame = factor_context.loc[
        factor_context["factor_definition_id"].astype(str).eq(SOURCE_FACTOR_DEFINITION_ID)
    ].copy()
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    frame["known_at"] = pd.to_datetime(frame["known_at"], errors="raise", utc=True)
    if frame.empty or frame.duplicated(["session_date"]).any():
        raise RelativeStrengthDefenseError("defense_factor_rows_are_empty_or_duplicated")
    by_session = frame.set_index("session_date")
    scores: list[RelativeStrengthWeeklyScore] = []
    for point in weekly_schedule.decisions:
        try:
            row = by_session.loc[point.decision_session]
        except KeyError as error:
            raise RelativeStrengthDefenseError("defense_factor_lacks_weekly_session") from error
        value = float(row["value"])
        if pd.notna(row["missing_reason"]) or not np.isfinite(value):
            raise RelativeStrengthDefenseError("defense_factor_is_not_computable")
        known_at = pd.Timestamp(row["known_at"]).to_pydatetime()
        if known_at > point.cutoff_at:
            raise RelativeStrengthDefenseError("defense_factor_is_known_after_cutoff")
        scores.append(
            RelativeStrengthWeeklyScore(
                signal_date=point.decision_session,
                execution_date=point.execution_session,
                input_known_at=known_at,
                risk_score=-Decimal(str(value)),
            )
        )
    decisions = evaluate_relative_strength_path(scores)
    fingerprint = sha256_hexdigest(
        {
            "schema": "migratory_bird.relative_strength_defense.v0.24",
            "defense_variant_key": DEFENSE_VARIANT_KEY,
            "source_factor_definition_id": SOURCE_FACTOR_DEFINITION_ID,
            "source_factor_materialization_id": source_factor_materialization_id,
            "weekly_schedule_id": weekly_schedule.schedule_id,
            "decisions": decisions,
        }
    )
    return RelativeStrengthDefenseResult(
        defense_variant_key=DEFENSE_VARIANT_KEY,
        source_factor_definition_id=SOURCE_FACTOR_DEFINITION_ID,
        source_factor_materialization_id=source_factor_materialization_id,
        weekly_schedule_id=str(weekly_schedule.schedule_id),
        result_fingerprint=fingerprint,
        decisions=decisions,
    )


def reserve_weight_from_risk_budget(risk_budget: Decimal) -> Decimal:
    if not Decimal(0) <= risk_budget <= Decimal(1):
        raise RelativeStrengthDefenseError("defense_risk_budget_is_invalid")
    return Decimal(1) - risk_budget


def apply_relative_strength_defense(
    result: RelativeStrengthDefenseResult,
) -> tuple[RelativeStrengthDefenseDecision, ...]:
    """Expose the validated decision path at the composed-policy boundary."""

    return result.decisions


def _linear_quantile(values: tuple[Decimal, ...], quantile: Decimal) -> Decimal:
    if not values:
        raise RelativeStrengthDefenseError("defense_threshold_history_is_empty")
    ordered = sorted(values)
    position = quantile * Decimal(len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - Decimal(lower)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


__all__ = [
    "DEFENSE_VARIANT_KEY",
    "SOURCE_FACTOR_DEFINITION_ID",
    "RelativeStrengthDefenseDecision",
    "RelativeStrengthDefenseError",
    "RelativeStrengthDefenseResult",
    "RelativeStrengthWeeklyScore",
    "apply_relative_strength_defense",
    "build_relative_strength_defense",
    "evaluate_relative_strength_path",
    "reserve_weight_from_risk_budget",
]
