from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo

import numpy as np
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
        not isinstance(values, list) or len(values) != len(timestamps) for values in arrays.values()
    ):
        raise ValueError("Yahoo reference arrays are empty or have different lengths")

    rows: list[dict[str, object]] = []
    for ordinal, epoch in enumerate(timestamps):
        values = {name: array[ordinal] for name, array in arrays.items()}
        if any(values[name] is None for name in ("open", "high", "low", "close")):
            raise ValueError("Yahoo reference OHLC contains a missing value")
        numeric = {
            name: float(values[name]) if values[name] is not None else None for name in arrays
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


class VixAvailabilityPending(ValueError):
    """A captured batch is valid but the requested observations are not yet usable."""

    def __init__(self, retry_at, publication=None):
        super().__init__("vix_waiting_for_available_observations")
        self.retry_at = retry_at
        self.publication = publication or {}


def parse_cboe_vix_payload(
    payload: bytes,
    *,
    start: date,
    end: date,
    source_as_of_at: datetime,
    available_only: bool = False,
) -> pd.DataFrame:
    """Preserve official observations; use explicit conservative research availability.

    The next New York calendar day is a research convention, not a vendor PIT claim.
    Current downloads cannot reconstruct historical vendor vintages.
    """
    if start > end or source_as_of_at.tzinfo is None:
        raise ValueError("cboe_vix_window_or_source_time_invalid")
    frame = pd.read_csv(BytesIO(payload))
    if list(frame.columns) != ["DATE", "OPEN", "HIGH", "LOW", "CLOSE"]:
        raise ValueError("cboe_vix_schema_invalid")
    sessions = pd.to_datetime(frame.DATE, format="%m/%d/%Y", errors="raise")
    if sessions.duplicated().any() or not sessions.is_monotonic_increasing:
        raise ValueError("cboe_vix_sessions_duplicate_or_unsorted")
    frame["session_date"] = sessions
    frame = frame.loc[(sessions.dt.date >= start) & (sessions.dt.date <= end)].copy()
    if frame.empty:
        raise ValueError("cboe_vix_requested_window_empty")
    values = frame[["OPEN", "HIGH", "LOW", "CLOSE"]].apply(pd.to_numeric, errors="raise")
    if not np.isfinite(values.to_numpy()).all() or (values <= 0).any().any():
        raise ValueError("cboe_vix_prices_not_finite_positive")
    if ((values.max(axis=1) > values.HIGH) | (values.min(axis=1) < values.LOW)).any():
        raise ValueError("cboe_vix_ohlc_inconsistent_in_requested_window")
    result = values.rename(
        columns={
            "OPEN": "open_reference",
            "HIGH": "high_reference",
            "LOW": "low_reference",
            "CLOSE": "close_reference",
        }
    )
    result.insert(0, "session_date", frame.session_date)
    result.insert(0, "series_key", "vix")
    result["volume_reference"] = np.nan
    result["source_as_of_at"] = source_as_of_at
    result["known_at"] = pd.to_datetime(
        [
            datetime.combine(
                d + timedelta(days=1), datetime.min.time(), ZoneInfo("America/New_York")
            )
            for d in frame.session_date.dt.date
        ],
        utc=True,
    )
    pending = result.known_at > pd.Timestamp(source_as_of_at)
    if pending.any() and not available_only:
        raise ValueError("cboe_vix_contains_unavailable_sessions")
    next_available = result.loc[pending, "known_at"].min() if pending.any() else None
    if pending.all():
        raise VixAvailabilityPending(next_available.to_pydatetime())
    result = result.loc[~pending].set_index(["series_key", "session_date"])
    result.attrs["availability_partition"] = {
        "deferred_rows": int(pending.sum()),
        "next_available_at": next_available.isoformat() if next_available is not None else None,
    }
    return result
