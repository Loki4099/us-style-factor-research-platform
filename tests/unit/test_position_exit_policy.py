from __future__ import annotations

from datetime import date, timedelta

from style_rotation.position.exit_policy import (
    AdjustedBar,
    PositionExitMode,
    PositionExitState,
    apply_base_selection_event,
    evaluate_position_exit,
    simple_atr,
)


def _bar(
    day: int,
    *,
    open_: float = 100,
    high: float = 102,
    low: float = 98,
    close: float = 100,
) -> AdjustedBar:
    return AdjustedBar(date(2026, 1, 1) + timedelta(days=day), open_, high, low, close)


def test_atr_uses_adjusted_ohlc_and_previous_close() -> None:
    bars = tuple(_bar(day) for day in range(21))
    assert simple_atr(bars) == 4.0


def test_stop_uses_strict_close_trigger_then_next_open_and_quarantines() -> None:
    state = PositionExitState(holding=True, entry_price=100, entry_atr=5)
    boundary = evaluate_position_exit(
        PositionExitMode.STOP_ATR2, state, _bar(1, low=89, close=90)
    )
    assert boundary.action == "held"

    triggered = evaluate_position_exit(
        PositionExitMode.STOP_ATR2, state, _bar(2, low=88, close=89)
    )
    assert triggered.action == "exit_scheduled"
    assert triggered.state.holding is True

    exited = evaluate_position_exit(
        PositionExitMode.STOP_ATR2,
        triggered.state,
        _bar(3, open_=87, high=90, low=86, close=88),
    )
    assert exited.action == "exited_at_next_open"
    assert exited.execution_price == 87
    assert exited.state.holding is False
    assert exited.state.quarantined is True


def test_take_profit_is_independent_and_reentry_requires_base_event() -> None:
    state = PositionExitState(holding=True, entry_price=100, entry_atr=5)
    triggered = evaluate_position_exit(
        PositionExitMode.TAKE_ATR3, state, _bar(1, close=116, high=117)
    )
    exited = evaluate_position_exit(
        PositionExitMode.TAKE_ATR3,
        triggered.state,
        _bar(2, open_=117, high=118, low=115, close=117),
    )
    after_exit = evaluate_position_exit(PositionExitMode.TAKE_ATR3, exited.state, _bar(3))
    assert after_exit.action == "flat"

    reentered = apply_base_selection_event(
        exited.state, selected=True, adjusted_open=101, entry_atr=4
    )
    assert reentered.action == "entered_at_base_event"
    assert reentered.state.holding is True


def test_retained_position_does_not_reset_entry_anchor() -> None:
    state = PositionExitState(holding=True, entry_price=100, entry_atr=5)
    retained = apply_base_selection_event(state, selected=True, adjusted_open=130, entry_atr=9)
    assert retained.action == "retained_without_reset"
    assert retained.state == state


def test_missing_entry_and_execution_data_fail_closed() -> None:
    blocked = apply_base_selection_event(
        PositionExitState(), selected=True, adjusted_open=None, entry_atr=None
    )
    assert blocked.action == "entry_blocked"
    assert blocked.state.holding is False

    pending = PositionExitState(
        holding=True,
        entry_price=100,
        entry_atr=5,
        pending_reason="stop_atr2_close_breach",
    )
    invalid_bar = _bar(1, open_=float("nan"))
    evaluation = evaluate_position_exit(PositionExitMode.BOTH_ATR2_ATR3, pending, invalid_bar)
    assert evaluation.action == "pending_exit"
    assert evaluation.state == pending
