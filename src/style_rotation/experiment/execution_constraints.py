"""Shared immutable execution-constraint lookups for Strategy and Backtest."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.experiment.market import MarketExecutionAdapter
from style_rotation.experiment.market_environment import load_market_execution_adapter
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    RunLifecycleEvent,
    RunSecurityAssetState,
)


class ExecutionConstraintInvariantError(ValueError):
    """Frozen execution evidence is internally contradictory."""


@dataclass(frozen=True, slots=True)
class ExecutionConstraintIndex:
    asset_states_by_security: dict[str, tuple[RunSecurityAssetState, ...]]
    lifecycle_by_security: dict[str, tuple[RunLifecycleEvent, ...]]
    settlements_by_session: dict[date, tuple[RunLifecycleEvent, ...]]
    market_execution_environment_key: str | None
    market_adapter: MarketExecutionAdapter | None


def build_execution_constraint_index(
    context: ResolvedRunContext,
) -> ExecutionConstraintIndex:
    asset_states: dict[str, list[RunSecurityAssetState]] = {}
    lifecycle: dict[str, list[RunLifecycleEvent]] = {}
    settlements: dict[date, list[RunLifecycleEvent]] = {}
    for state in context.security_asset_states:
        asset_states.setdefault(str(state.security_sid), []).append(state)
    for lifecycle_item in context.lifecycle_events:
        lifecycle.setdefault(str(lifecycle_item.security_sid), []).append(lifecycle_item)
        if lifecycle_item.settlement_session is not None:
            settlements.setdefault(lifecycle_item.settlement_session, []).append(
                lifecycle_item
            )
    environment_key = getattr(context, "market_execution_environment_key", None)
    market_adapter = (
        None
        if environment_key is None
        else load_market_execution_adapter(
            current_research_method_registry().market_environment(environment_key)
        )
    )
    return ExecutionConstraintIndex(
        asset_states_by_security={key: tuple(value) for key, value in asset_states.items()},
        lifecycle_by_security={key: tuple(value) for key, value in lifecycle.items()},
        settlements_by_session={key: tuple(value) for key, value in settlements.items()},
        market_execution_environment_key=environment_key,
        market_adapter=market_adapter,
    )


def is_tradable(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    if _is_terminal(index, security_sid, session):
        return False
    state = _state_at(index, security_sid, session)
    return state.is_tradable if state is not None else True


def can_enter(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    return _can_trade_side(index, security_sid, session, side="buy")


def can_exit(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    return _can_trade_side(index, security_sid, session, side="sell")


def _can_trade_side(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
    *,
    side: str,
) -> bool:
    if _is_terminal(index, security_sid, session):
        return False
    state = _state_at(index, security_sid, session)
    if state is None:
        return True
    adapter = index.market_adapter
    if adapter is None:
        return state.is_tradable
    if side == "buy":
        return adapter.can_enter(
            base_tradable=state.is_tradable,
            reason_codes=state.reason_codes,
        )
    return adapter.can_exit(
        base_tradable=state.is_tradable,
        reason_codes=state.reason_codes,
    )


def _is_terminal(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    terminal = tuple(
        item
        for item in index.lifecycle_by_security.get(security_sid, ())
        if item.last_trading_session is not None and session > item.last_trading_session
    )
    return bool(terminal)


def _state_at(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> RunSecurityAssetState | None:
    matches = tuple(
        item
        for item in index.asset_states_by_security.get(security_sid, ())
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
    )
    if len(matches) > 1:
        raise ExecutionConstraintInvariantError("trading_state_intervals_overlap")
    return matches[0] if matches else None


def has_frozen_evidence(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    states = tuple(
        item
        for item in index.asset_states_by_security.get(security_sid, ())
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


def has_trade_restriction_evidence(
    index: ExecutionConstraintIndex,
    security_sid: str,
    session: date,
) -> bool:
    if _is_terminal(index, security_sid, session):
        return has_frozen_evidence(index, security_sid, session)
    state = _state_at(index, security_sid, session)
    if state is None or not state.reason_codes:
        return False
    if not state.is_tradable:
        return bool(state.valuation_state)
    return True


__all__ = [
    "ExecutionConstraintIndex",
    "ExecutionConstraintInvariantError",
    "build_execution_constraint_index",
    "can_enter",
    "can_exit",
    "has_frozen_evidence",
    "has_trade_restriction_evidence",
    "is_tradable",
]
