from __future__ import annotations

from typing import Any

import pandas as pd

# This is the single request profile shared by the current snapshot and ETF
# acquisition adapters.  The retired row-model/provider implementation that used
# to live in this module is intentionally not retained.
YAHOO_DOWNLOAD_PARAMETERS: dict[str, Any] = {
    "interval": "1d",
    "auto_adjust": False,
    "back_adjust": False,
    "actions": True,
    "repair": False,
    "keepna": True,
    "prepost": False,
    "rounding": False,
    "threads": False,
    "group_by": "ticker",
    "progress": False,
    "ignore_tz": True,
    "multi_level_index": True,
}


def _symbol_frame(frame: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Return one ticker's frame from either supported yfinance column layout."""
    if isinstance(frame.columns, pd.MultiIndex):
        if symbol in frame.columns.get_level_values(0):
            return frame[symbol]
        if symbol in frame.columns.get_level_values(1):
            return frame.xs(symbol, axis=1, level=1)
    if len(frame.columns) and not isinstance(frame.columns, pd.MultiIndex):
        return frame
    raise ValueError(f"Yahoo response does not contain ticker {symbol}")
