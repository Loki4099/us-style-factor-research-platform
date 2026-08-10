from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal

QUANTUM = Decimal("1e-18")


def single_signal_identity(values: Sequence[Decimal | None]) -> Decimal | None:
    if len(values) != 1:
        raise ValueError("single_signal_identity requires exactly one input")
    return values[0]


def flat_equal_weight_mean(values: Sequence[Decimal | None]) -> Decimal | None:
    """Frozen M2 complete-case deterministic mean in explicit input order."""

    if not values:
        raise ValueError("flat_equal_weight_mean requires at least one input")
    if any(value is None for value in values):
        return None
    present = tuple(value for value in values if value is not None)
    return (sum(present, Decimal(0)) / Decimal(len(present))).quantize(
        QUANTUM, rounding=ROUND_HALF_EVEN
    )
