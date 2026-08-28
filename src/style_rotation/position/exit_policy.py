from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from statistics import fmean


class PositionExitMode(StrEnum):
    NONE = "NONE"
    STOP_ATR2 = "STOP_ATR2"
    TAKE_ATR3 = "TAKE_ATR3"
    BOTH_ATR2_ATR3 = "BOTH_ATR2_ATR3"


@dataclass(frozen=True)
class AdjustedBar:
    session: date
    open: float
    high: float
    low: float
    close: float

    @property
    def valid(self) -> bool:
        values = (self.open, self.high, self.low, self.close)
        return all(math.isfinite(value) and value > 0 for value in values) and (
            self.high >= max(self.open, self.close, self.low)
            and self.low <= min(self.open, self.close, self.high)
        )


@dataclass(frozen=True)
class PositionExitState:
    holding: bool = False
    entry_price: float | None = None
    entry_atr: float | None = None
    pending_reason: LiteralExitReason | None = None
    quarantined: bool = False


LiteralExitReason = str


@dataclass(frozen=True)
class ExitEvaluation:
    state: PositionExitState
    action: str
    reason: str | None = None
    execution_price: float | None = None


def simple_atr(bars: tuple[AdjustedBar, ...], *, window: int = 20) -> float | None:
    """Return a simple ATR over total-return-adjusted OHLC bars."""
    if window < 1 or len(bars) < window + 1:
        return None
    selected = bars[-(window + 1) :]
    if any(not bar.valid for bar in selected):
        return None
    ranges = []
    for previous, current in zip(selected, selected[1:], strict=False):
        ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    value = fmean(ranges)
    return value if math.isfinite(value) and value > 0 else None


def apply_base_selection_event(
    state: PositionExitState,
    *,
    selected: bool,
    adjusted_open: float | None,
    entry_atr: float | None,
) -> ExitEvaluation:
    """Apply a scheduled base-strategy selection event.

    Retained positions preserve their original entry anchor. A quarantined name may
    only re-enter here. Missing entry data fails closed and creates no position.
    """
    if not selected:
        return ExitEvaluation(PositionExitState(), "base_not_selected")
    if state.holding:
        return ExitEvaluation(state, "retained_without_reset")
    valid_entry = (
        adjusted_open is not None
        and entry_atr is not None
        and math.isfinite(adjusted_open)
        and math.isfinite(entry_atr)
        and adjusted_open > 0
        and entry_atr > 0
    )
    if not valid_entry:
        return ExitEvaluation(
            PositionExitState(quarantined=True),
            "entry_blocked",
            reason="missing_or_invalid_adjusted_ohlc_atr",
        )
    return ExitEvaluation(
        PositionExitState(
            holding=True,
            entry_price=adjusted_open,
            entry_atr=entry_atr,
        ),
        "entered_at_base_event",
        execution_price=adjusted_open,
    )


def evaluate_position_exit(
    mode: PositionExitMode,
    state: PositionExitState,
    bar: AdjustedBar,
) -> ExitEvaluation:
    """Evaluate close-only triggers and execute a prior trigger at the next open."""
    if not state.holding:
        return ExitEvaluation(state, "flat")
    if state.pending_reason is not None:
        if not bar.valid:
            return ExitEvaluation(state, "pending_exit", reason="missing_execution_open")
        return ExitEvaluation(
            PositionExitState(quarantined=True),
            "exited_at_next_open",
            reason=state.pending_reason,
            execution_price=bar.open,
        )
    if mode is PositionExitMode.NONE:
        return ExitEvaluation(state, "held")
    if not bar.valid or state.entry_price is None or state.entry_atr is None:
        return ExitEvaluation(state, "held_fail_closed", reason="missing_or_invalid_adjusted_ohlc")

    stop_level = state.entry_price - 2.0 * state.entry_atr
    take_level = state.entry_price + 3.0 * state.entry_atr
    stop_enabled = mode in {PositionExitMode.STOP_ATR2, PositionExitMode.BOTH_ATR2_ATR3}
    take_enabled = mode in {PositionExitMode.TAKE_ATR3, PositionExitMode.BOTH_ATR2_ATR3}
    reason: str | None = None
    if stop_enabled and bar.close < stop_level:
        reason = "stop_atr2_close_breach"
    elif take_enabled and bar.close > take_level:
        reason = "take_atr3_close_breach"
    if reason is None:
        return ExitEvaluation(state, "held")
    return ExitEvaluation(replace(state, pending_reason=reason), "exit_scheduled", reason=reason)
