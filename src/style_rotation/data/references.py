from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd


def parse_yahoo_reference_payload(
    payload: bytes,
    *,
    series_key: str,
    provider_symbol: str,
    source_as_of_at: datetime,
) -> pd.DataFrame:
    """Parse a frozen Yahoo chart response as a non-tradable reference series."""

    if not series_key or series_key.strip() != series_key:
        raise ValueError("Reference series_key must be nonempty and normalized")
    if source_as_of_at.tzinfo is None or source_as_of_at.utcoffset() is None:
        raise ValueError("Reference source_as_of_at must be timezone-aware")
    try:
        document = json.loads(payload, parse_float=Decimal)
        if document["chart"].get("error") is not None:
            raise ValueError("Yahoo chart reports an error")
        result = document["chart"]["result"][0]
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
        metadata = result["meta"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("Yahoo reference payload is invalid") from error
    if str(metadata.get("symbol", "")).upper() != provider_symbol.upper():
        raise ValueError("Yahoo reference symbol differs from the request")
    timezone = ZoneInfo(metadata.get("exchangeTimezoneName", "America/New_York"))
    arrays = {name: quote.get(name) for name in ("open", "high", "low", "close", "volume")}
    if not timestamps or any(
        not isinstance(values, list) or len(values) != len(timestamps)
        for values in arrays.values()
    ):
        raise ValueError("Yahoo reference arrays are empty or have different lengths")

    rows: list[dict[str, object]] = []
    for ordinal, epoch in enumerate(timestamps):
        values = {name: array[ordinal] for name, array in arrays.items()}
        if any(values[name] is None for name in ("open", "high", "low", "close")):
            raise ValueError("Yahoo reference OHLC contains a missing value")
        numeric = {
            name: float(values[name]) if values[name] is not None else None
            for name in arrays
        }
        assert numeric["open"] is not None
        assert numeric["high"] is not None
        assert numeric["low"] is not None
        assert numeric["close"] is not None
        open_value = numeric["open"]
        high_value = numeric["high"]
        low_value = numeric["low"]
        close_value = numeric["close"]
        if min(open_value, high_value, low_value, close_value) <= 0:
            raise ValueError("Yahoo reference OHLC must be positive")
        if high_value < max(open_value, low_value, close_value):
            raise ValueError("Yahoo reference high is invalid")
        if low_value > min(open_value, high_value, close_value):
            raise ValueError("Yahoo reference low is invalid")
        if numeric["volume"] is not None and numeric["volume"] < 0:
            raise ValueError("Yahoo reference volume must be nonnegative")
        rows.append(
            {
                "series_key": series_key,
                "session_date": datetime.fromtimestamp(int(epoch), timezone).date(),
                "open_reference": numeric["open"],
                "high_reference": numeric["high"],
                "low_reference": numeric["low"],
                "close_reference": numeric["close"],
                "volume_reference": numeric["volume"],
                "source_as_of_at": source_as_of_at,
            }
        )
    frame = pd.DataFrame(rows)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    if frame.duplicated(["series_key", "session_date"]).any():
        raise ValueError("Yahoo reference payload contains duplicate sessions")
    if not frame["session_date"].is_monotonic_increasing:
        raise ValueError("Yahoo reference sessions must be sorted")
    return frame.set_index(["series_key", "session_date"])
