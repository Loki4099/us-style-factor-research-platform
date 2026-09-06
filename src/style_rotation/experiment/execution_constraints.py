"""Shared immutable execution-constraint lookups for Strategy and Backtest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    RunLifecycleEvent,
    RunSecurityEligibility,
)


class ExecutionConstraintInvariantError(ValueError):
    """Frozen execution evidence is internally contradictory."""


@dataclass(frozen=True, slots=True)
class ExecutionConstraintIndex:
    eligibility_by_security: dict[str, tuple[RunSecurityEligibility, ...]]
    lifecycle_by_security: dict[str, tuple[RunLifecycleEvent, ...]]
    settlements_by_session: dict[date, tuple[RunLifecycleEvent, ...]]


def build_execution_constraint_index(
    context: ResolvedRunContext,
) -> ExecutionConstraintIndex:
    eligibility: dict[str, list[RunSecurityEligibility]] = {}
    lifecycle: dict[str, list[RunLifecycleEvent]] = {}
    settlements: dict[date, list[RunLifecycleEvent]] = {}
    for eligibility_item in context.security_eligibility:
        eligibility.setdefault(str(eligibility_item.security_sid), []).append(
            eligibility_item
        )
    for lifecycle_item in context.lifecycle_events:
        lifecycle.setdefault(str(lifecycle_item.security_sid), []).append(lifecycle_item)
        if lifecycle_item.settlement_session is not None:
            settlements.setdefault(lifecycle_item.settlement_session, []).append(
                lifecycle_item
            )
    return ExecutionConstraintIndex(
        eligibility_by_security={key: tuple(value) for key, value in eligibility.items()},
        lifecycle_by_security={key: tuple(value) for key, value in lifecycle.items()},
        settlements_by_session={key: tuple(value) for key, value in settlements.items()},
    )


def is_tradable(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    terminal = tuple(
        item
        for item in index.lifecycle_by_security.get(security_sid, ())
        if item.last_trading_session is not None and session > item.last_trading_session
    )
    if terminal:
        return False
    matches = tuple(
        item
        for item in index.eligibility_by_security.get(security_sid, ())
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
    )
    if len(matches) > 1:
        raise ExecutionConstraintInvariantError("trading_state_intervals_overlap")
    return matches[0].is_tradable if matches else True


def has_frozen_evidence(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    states = tuple(
        item
        for item in index.eligibility_by_security.get(security_sid, ())
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
        and not item.is_tradable
    )
    lifecycle = tuple(
        item
        for item in index.lifecycle_by_security.get(security_sid, ())
        if item.last_trading_session is not None
        and session > item.last_trading_session
        and item.settlement_session is not None
        and session <= item.settlement_session
    )
    return bool(
        any(item.reason_codes and item.valuation_state for item in states) or lifecycle
    )


__all__ = [
    "ExecutionConstraintIndex",
    "ExecutionConstraintInvariantError",
    "build_execution_constraint_index",
    "has_frozen_evidence",
    "is_tradable",
]
