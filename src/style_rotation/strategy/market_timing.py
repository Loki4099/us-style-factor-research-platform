"""Causal daily timing and target composition, independent of model and schedule."""

from __future__ import annotations

from bisect import bisect_right, insort
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import Literal

from pydantic import Field, model_validator

from style_rotation.catalog.research_contract_types import (
    ExpandingPercentileTimingRuleSeed,
    MarketTimingInputBindingSeed,
    ScalarRiskOverlayRuleSeed,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.core.contract_types import StrictModel

type TimingState = Literal["neutral", "defensive"]


class TimingObservation(StrictModel):
    session_date: date
    known_at: datetime
    decision_cutoff: datetime
    raw_value: float | None

    @model_validator(mode="after")
    def validate_availability(self) -> TimingObservation:
        if self.known_at.utcoffset() is None or self.decision_cutoff.utcoffset() is None:
            raise ValueError("Timing timestamps must be timezone-aware")
        if self.known_at > self.decision_cutoff:
            raise ValueError("Timing observation is not known at the decision cutoff")
        if self.session_date != self.decision_cutoff.date():
            raise ValueError("Timing session differs from the local decision date")
        if self.raw_value is not None and not isfinite(self.raw_value):
            raise ValueError("Represent unavailable timing values as null, not NaN or infinity")
        return self


class TimingEvent(StrictModel):
    observation: TimingObservation
    reference_observations: int = Field(ge=0)
    percentile: float | None
    risk_percentile: float | None
    state_before: TimingState
    state_after: TimingState
    ready: bool
    valid_state_observation: bool
    activation: Literal["next_session"] = "next_session"


class PortfolioTimingBinding(StrictModel):
    scope: Literal["PORTFOLIO"]
    input_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class TimingCheckpoint(StrictModel):
    schema_version: Literal["daily_timing_checkpoint.v1"] = "daily_timing_checkpoint.v1"
    input_binding: MarketTimingInputBindingSeed
    rule: ExpandingPercentileTimingRuleSeed
    sorted_history: tuple[float, ...]
    state: TimingState
    ready: bool
    last_event: TimingEvent | None

    @model_validator(mode="after")
    def validate_history(self) -> TimingCheckpoint:
        if any(not isfinite(value) for value in self.sorted_history):
            raise ValueError("Timing checkpoint history must be finite")
        if tuple(sorted(self.sorted_history)) != self.sorted_history:
            raise ValueError("Timing checkpoint history must be sorted")
        if not self.ready and self.state != "neutral":
            raise ValueError("Timing checkpoint cannot be defensive before readiness")
        if self.last_event is None and (self.sorted_history or self.ready):
            raise ValueError("Nonempty timing checkpoint requires a last event")
        if self.last_event is not None:
            event = self.last_event
            if event.state_after != self.state or event.ready != self.ready:
                raise ValueError("Timing checkpoint state differs from its last event")
            expected = event.reference_observations + (event.observation.raw_value is not None)
            if len(self.sorted_history) != expected:
                raise ValueError("Timing checkpoint reference count differs")
        return self


class ExpandingPercentileStateMachine:
    """One operational stream per exact input binding and rule.

    The caller supplies completed daily observations. Calendar resolution and next-open
    execution stay in the execution layer; an event is never a same-close order.
    """

    def __init__(
        self,
        binding: MarketTimingInputBindingSeed | PortfolioTimingBinding,
        rule: ExpandingPercentileTimingRuleSeed,
        *,
        checkpoint: TimingCheckpoint | None = None,
    ) -> None:
        if checkpoint is not None and (
            checkpoint.input_binding != binding or checkpoint.rule != rule
        ):
            raise ValueError("Timing checkpoint belongs to another input revision or rule")
        self.binding = binding
        self.rule = rule
        self._history = list(checkpoint.sorted_history) if checkpoint else []
        self._state: TimingState = checkpoint.state if checkpoint else "neutral"
        self._ready = checkpoint.ready if checkpoint else False
        self._last_event = checkpoint.last_event if checkpoint else None

    @property
    def stream_id(self) -> str:
        return sha256_hexdigest(
            {
                "schema": "daily_timing_stream.v1",
                "binding": self.binding.model_dump(mode="json"),
                "rule": self.rule.model_dump(mode="json"),
            }
        )

    def checkpoint(self) -> TimingCheckpoint:
        if isinstance(self.binding, PortfolioTimingBinding):
            raise ValueError("Portfolio checkpoints require the framework product migration")
        return TimingCheckpoint(
            input_binding=self.binding,
            rule=self.rule,
            sorted_history=tuple(self._history),
            state=self._state,
            ready=self._ready,
            last_event=self._last_event,
        )

    def observe(self, observation: TimingObservation, *, update_state: bool = True) -> TimingEvent:
        if self._last_event is not None:
            previous = self._last_event.observation
            if observation == previous:
                return self._last_event
            if observation.session_date <= previous.session_date:
                raise ValueError(
                    "Timing observations must advance; conflicting replay is forbidden"
                )
            if observation.decision_cutoff <= previous.decision_cutoff:
                raise ValueError("Timing decision cutoff must advance")
        count = len(self._history)
        value = observation.raw_value
        percentile = None
        risk_percentile = None
        before = self._state
        if value is not None and count >= self.rule.minimum_reference_observations:
            percentile = bisect_right(self._history, value) / count
            risk_percentile = percentile if self.rule.risk_map == 1 else 1 - percentile
            if update_state and (self._ready or self.rule.first_ready_policy == "apply_thresholds"):
                if risk_percentile >= float(self.rule.entry_percentile):
                    self._state = "defensive"
                elif risk_percentile <= float(self.rule.exit_percentile):
                    self._state = "neutral"
            if update_state:
                self._ready = True
        # Insert only after evaluating: the current value never enters its own ECDF.
        if value is not None:
            insort(self._history, value)
        event = TimingEvent(
            observation=observation,
            reference_observations=count,
            percentile=percentile,
            risk_percentile=risk_percentile,
            state_before=before,
            state_after=self._state,
            ready=self._ready,
            valid_state_observation=percentile is not None,
        )
        self._last_event = event
        return event


@dataclass(frozen=True)
class OverlayTarget:
    asset_weights: tuple[tuple[str, Decimal], ...]
    cash_weight: Decimal
    risk_scalar: Decimal


def compose_scalar_target(
    parent_target: Mapping[str, Decimal],
    state: TimingState,
    rule: ScalarRiskOverlayRuleSeed,
) -> OverlayTarget:
    """Scale the latest legal parent intent once; never use drifted actual holdings."""
    if state not in ("neutral", "defensive"):
        raise ValueError("Unknown timing state")
    if any(not key or not value.is_finite() or value < 0 for key, value in parent_target.items()):
        raise ValueError("Parent target must have named assets and finite long-only weights")
    if sum(parent_target.values(), Decimal(0)) > 1:
        raise ValueError("Parent target cannot borrow")
    scalar = Decimal(rule.defensive_floor if state == "defensive" else rule.neutral_exposure)
    weights = tuple((key, value * scalar) for key, value in sorted(parent_target.items()))
    return OverlayTarget(weights, Decimal(1) - sum((v for _, v in weights), Decimal(0)), scalar)


@dataclass(frozen=True)
class TimingTargetDecision:
    decision_session: date
    execution_session: date
    parent_decision_session: date
    parent_changed: bool
    timing_changed: bool
    target: OverlayTarget


def build_timing_target_decisions(
    parent_targets: Mapping[date, Mapping[str, Decimal]],
    events: Sequence[TimingEvent],
    completed_calendar: Sequence[date],
    rule: ScalarRiskOverlayRuleSeed,
) -> tuple[TimingTargetDecision, ...]:
    """Compose each next-session intent once from both close-time decisions.

    The calendar includes the next legal execution session after the final observation.
    A fixed basket is represented by one initial parent target. Unchanged days emit no
    rebalance: drifted holdings must not be reset daily.
    """
    sessions = tuple(completed_calendar)
    if not sessions or tuple(sorted(set(sessions))) != sessions:
        raise ValueError("Timing execution calendar must be strictly ordered and unique")
    next_sessions = dict(zip(sessions[:-1], sessions[1:], strict=True))
    event_dates = tuple(event.observation.session_date for event in events)
    if tuple(sorted(set(event_dates))) != event_dates:
        raise ValueError("Timing events must be strictly ordered and unique")
    if not set(parent_targets) <= set(event_dates):
        raise ValueError("Every parent decision requires a same-session timing observation")
    if any(session not in next_sessions for session in event_dates):
        raise ValueError("Timing observation lacks its next legal execution session")
    if event_dates:
        between = tuple(s for s in sessions if event_dates[0] <= s <= event_dates[-1])
        if between != event_dates:
            raise ValueError("Daily timing stream has a missing calendar observation")
    decisions: list[TimingTargetDecision] = []
    parent: Mapping[str, Decimal] | None = None
    parent_date: date | None = None
    previous_state: TimingState | None = None
    for event in events:
        session = event.observation.session_date
        if previous_state is not None and event.state_before != previous_state:
            raise ValueError("Timing event state continuity is broken")
        previous_state = event.state_after
        parent_changed = session in parent_targets
        if parent_changed:
            parent = parent_targets[session]
            parent_date = session
        timing_changed = event.state_before != event.state_after
        if parent is None or parent_date is None or not (parent_changed or timing_changed):
            continue
        decisions.append(
            TimingTargetDecision(
                decision_session=session,
                execution_session=next_sessions[session],
                parent_decision_session=parent_date,
                parent_changed=parent_changed,
                timing_changed=timing_changed,
                target=compose_scalar_target(parent, event.state_after, rule),
            )
        )
    return tuple(decisions)
