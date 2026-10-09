from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class TotalReturnOhlc:
    """One append-stable total-return coordinate for a single Listing."""

    period_return: FloatArray
    total_return_index: FloatArray
    adjustment_factor: FloatArray
    open_adjusted: FloatArray
    high_adjusted: FloatArray
    low_adjusted: FloatArray
    close_adjusted: FloatArray


def calculate_total_return_ohlc(
    *,
    open_price: Any,
    high_price: Any,
    low_price: Any,
    close_price: Any,
    cash_dividend: Any,
    capital_gain_distribution: Any,
    base_session_is_anchor: bool = False,
    security_distribution_value: Any = None,
) -> TotalReturnOhlc:
    """Build the only price coordinate allowed for factors and backtests.

    Provider OHLC must already be split-normalized.  Cash distributions are
    applied on their effective session, so for every session after the base::

        gross_return[t] = (close[t] + dividend[t] + capital_gain[t]) / close[t-1]

    The first published canonical session is frozen at index value 1.0.  Because
    the series is forward-cumulative, appending a later session never rescales
    earlier values.  Prepending an earlier session therefore requires a new price
    coordinate version.  Provider adjusted close is deliberately not an input.
    """

    open_values = _one_dimensional("open_price", open_price)
    high_values = _one_dimensional("high_price", high_price)
    low_values = _one_dimensional("low_price", low_price)
    close_values = _one_dimensional("close_price", close_price)
    dividend_values = _one_dimensional("cash_dividend", cash_dividend)
    capital_gain_values = _one_dimensional("capital_gain_distribution", capital_gain_distribution)
    noncash_values = (
        np.zeros(len(close_values), dtype=np.float64) if security_distribution_value is None
        else _one_dimensional("security_distribution_value", security_distribution_value)
    )
    arrays = (
        open_values,
        high_values,
        low_values,
        close_values,
        dividend_values,
        capital_gain_values,
        noncash_values,
    )
    if not len(close_values) or any(len(values) != len(close_values) for values in arrays):
        raise ValueError("total-return inputs must be nonempty and equally sized")
    if any(not np.isfinite(values).all() for values in arrays):
        raise ValueError("total-return inputs must be finite")
    if any((values <= 0).any() for values in arrays[:4]):
        raise ValueError("total-return OHLC prices must be positive")
    if any((v < 0).any() for v in (dividend_values, capital_gain_values, noncash_values)):
        raise ValueError("total-return distributions must be nonnegative")
    if not base_session_is_anchor and (dividend_values[0] != 0.0 or capital_gain_values[0] != 0.0 or noncash_values[0] != 0.0):
        raise ValueError(
            "base-session distributions require a prior close and a new earlier coordinate base"
        )
    if (high_values < np.maximum.reduce((open_values, low_values, close_values))).any() or (
        low_values > np.minimum.reduce((open_values, high_values, close_values))
    ).any():
        raise ValueError("total-return OHLC geometry is invalid")

    distributions = dividend_values + capital_gain_values + noncash_values
    gross_return = np.ones(len(close_values), dtype=np.float64)
    gross_return[1:] = (close_values[1:] + distributions[1:]) / close_values[:-1]
    if (gross_return <= 0).any() or not np.isfinite(gross_return).all():
        raise ValueError("total-return gross return must be finite and positive")

    total_return_index = np.cumprod(gross_return, dtype=np.float64)
    adjustment_factor = total_return_index / close_values
    period_return = gross_return - 1.0
    period_return[0] = np.nan
    return TotalReturnOhlc(
        period_return=period_return,
        total_return_index=total_return_index,
        adjustment_factor=adjustment_factor,
        open_adjusted=open_values * adjustment_factor,
        high_adjusted=high_values * adjustment_factor,
        low_adjusted=low_values * adjustment_factor,
        close_adjusted=total_return_index.copy(),
    )


def _one_dimensional(name: str, values: Any) -> FloatArray:
    result = np.asarray(values, dtype=np.float64)
    if result.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    return result
