"""Bind ordinary Security factor observations to a daily strategy overlay."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import cached_property

import pandas as pd

from style_rotation.catalog.research_contract_types import (
    ExpandingPercentileTimingRuleSeed,
    MarketTimingInputBindingSeed,
    MarketTimingMethodSeed,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.strategy.market_timing import (
    ExpandingPercentileStateMachine,
    TimingEvent,
    TimingObservation,
    TimingTargetDecision,
    build_timing_target_decisions,
)
from style_rotation.strategy.runtime import StrategyRuntimeResult


@dataclass(frozen=True)
class MarketTimingStream:
    binding: MarketTimingInputBindingSeed
    rule: ExpandingPercentileTimingRuleSeed
    events: tuple[TimingEvent, ...]

    def __post_init__(self) -> None:
        if not self.events:
            raise ValueError("Market timing stream is empty")
        machine = ExpandingPercentileStateMachine(self.binding, self.rule)
        previous = None
        for event in self.events:
            if previous is not None and event.observation.session_date <= previous:
                raise ValueError("Market timing stream sessions must advance")
            if machine.observe(event.observation) != event:
                raise ValueError("Market timing event differs from its causal state rule")
            previous = event.observation.session_date

    @cached_property
    def fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "schema": "market_timing_observation_stream.v1",
                "binding": self.binding.model_dump(mode="json"),
                "rule": self.rule.model_dump(mode="json"),
                "events": tuple(event.model_dump(mode="json") for event in self.events),
            }
        )


def evaluate_market_timing_stream(
    binding: MarketTimingInputBindingSeed,
    rule: ExpandingPercentileTimingRuleSeed,
    observations: Sequence[TimingObservation],
) -> MarketTimingStream:
    machine = ExpandingPercentileStateMachine(binding, rule)
    events = tuple(machine.observe(observation) for observation in observations)
    if not events:
        raise ValueError("Market timing requires completed daily observations")
    if len({e.observation.session_date for e in events}) != len(events):
        raise ValueError("Market timing batch contains duplicate observations")
    return MarketTimingStream(binding, rule, events)


@dataclass(frozen=True)
class MarketTimingOverlayResult:
    run_context_id: str
    parent_target_id: uuid.UUID
    parent_target_fingerprint: str
    calendar_revision_id: uuid.UUID
    method: MarketTimingMethodSeed
    stream: MarketTimingStream
    decisions: tuple[TimingTargetDecision, ...]

    @cached_property
    def fingerprint(self) -> str:
        identity = {
            "parent_target_id": self.parent_target_id,
            "parent_target_fingerprint": self.parent_target_fingerprint,
            "timing_stream_fingerprint": self.stream.fingerprint,
            "allocation_rule": {
                "method_key": self.method.method_key,
                "version_number": self.method.version_number,
                "parameters": self.method.allocation.model_dump(mode="json"),
            },
            "calendar_revision_id": self.calendar_revision_id,
            "execution_sessions": self.decisions,
        }
        if set(identity) != set(self.method.identity_fields):
            raise ValueError("Timing target identity differs from the registered method")
        return sha256_hexdigest(identity)


def common_execution_sessions(inputs: ResolvedRunInputs) -> tuple[date, ...]:
    calendar = inputs._frame_view("calendar")
    selected = calendar.loc[
        calendar["calendar_key"].astype(str).isin(inputs.context.calendar_keys)
    ].copy()
    selected["session_date"] = pd.to_datetime(selected["session_date"]).dt.date
    if selected.duplicated(["calendar_key", "session_date"]).any():
        raise ValueError("Timing calendar has duplicate sessions")
    counts = selected.groupby("session_date", sort=True)["calendar_key"].nunique()
    return tuple(day for day, count in counts.items() if count == len(inputs.context.calendar_keys))


def build_market_timing_overlay(
    inputs: ResolvedRunInputs,
    parent: StrategyRuntimeResult,
    stream: MarketTimingStream,
    method: MarketTimingMethodSeed,
) -> MarketTimingOverlayResult:
    if parent.run_context_id != inputs.context.run_context_id:
        raise ValueError("Timing parent belongs to another run context")
    if parent.request.defense_variant_key != "none":
        raise ValueError("Market timing cannot silently combine with another defense")
    if stream.rule != method.rule:
        raise ValueError("Timing stream rule differs from the selected method")
    sessions = common_execution_sessions(inputs)
    next_sessions = dict(zip(sessions[:-1], sessions[1:], strict=True))
    if not parent.decisions:
        raise ValueError("Market timing requires a legal initial parent decision")
    parent_targets: dict[date, dict[str, Decimal]] = {}
    for decision in parent.decisions:
        if next_sessions.get(decision.decision_session) != decision.execution_session:
            raise ValueError("Parent execution is not the next common legal session")
        weights = {str(p.security_sid): Decimal(str(p.target_weight)) for p in decision.positions}
        # The parent uses float64. Reconcile only its roundoff above one, never real leverage.
        excess = sum(weights.values(), Decimal(0)) - 1
        if excess > Decimal("1e-12"):
            raise ValueError("Parent target exceeds its capital budget")
        if excess > 0:
            largest = max(weights, key=lambda key: (weights[key], key))
            weights[largest] -= excess
        if decision.decision_session in parent_targets:
            raise ValueError("Parent has duplicate decision sessions")
        parent_targets[decision.decision_session] = weights
    first = min(parent_targets)
    # Preserve the final close observation in the stream; without a next session it
    # cannot yet create an executable target in this bounded historical replay.
    events = tuple(
        event
        for event in stream.events
        if event.observation.session_date >= first
        and event.observation.session_date in next_sessions
    )
    required_dates = {
        day for day in next_sessions if first <= day < inputs.context.window.result_end_session
    }
    if not required_dates <= {event.observation.session_date for event in events}:
        raise ValueError("Timing stream does not cover the complete parent execution window")
    decisions = build_timing_target_decisions(parent_targets, events, sessions, method.allocation)
    return MarketTimingOverlayResult(
        inputs.context.run_context_id,
        parent.target_dataset_id,
        parent.target_fingerprint,
        inputs.context.binding("calendar").dataset_revision_id,
        method,
        stream,
        decisions,
    )
