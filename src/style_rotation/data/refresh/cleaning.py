from __future__ import annotations

import hashlib
import io
from datetime import datetime

import pandas as pd

from style_rotation.data.etf.canonical import parse_yahoo_chart_snapshot


def clean_yahoo_chart_payload(
    payload: bytes,
    *,
    symbol: str,
    asset_id: str,
    security_id: str,
    as_of_at: datetime,
) -> pd.DataFrame:
    """Clean one exact Yahoo chart response using the audited action parser."""

    parsed = parse_yahoo_chart_snapshot(
        payload,
        symbol=symbol,
        security_id=security_id,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    rows: list[dict[str, object]] = []
    for item in parsed.rows:
        if item["total_return_index"] is None:
            raise ValueError("Yahoo chart has a broken total-return action chain")
        provider = item["provider_split_normalized_ohlcv"]
        distributions = item["cash_distributions"]
        split = item["split_event"]
        assert isinstance(provider, dict)
        assert isinstance(distributions, dict)
        assert isinstance(split, dict)
        rows.append(
            {
                "asset_id": asset_id,
                "session_date": item["session_date"],
                "open_provider_split_adj": provider["open"],
                "high_provider_split_adj": provider["high"],
                "low_provider_split_adj": provider["low"],
                "close_provider_split_adj": provider["close"],
                "close_raw": item["raw_as_traded_ohlcv"]["close"],
                "provider_adj_close_evidence": item["provider_adj_close"],
                "volume_raw": provider["volume"],
                "dividend_raw": distributions["dividend"],
                "capital_gain_raw": distributions["capital_gain"],
                "split_ratio_raw": split["ratio"],
                "source_as_of_at": as_of_at,
                "source_row_fingerprint": item["row_fingerprint"],
            }
        )
    frame = pd.DataFrame(rows)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    numeric = tuple(
        key
        for key in frame.columns
        if key not in {"asset_id", "session_date", "source_as_of_at", "source_row_fingerprint"}
    )
    frame[list(numeric)] = frame[list(numeric)].apply(pd.to_numeric, errors="coerce")
    frame = frame.set_index(["asset_id", "session_date"]).sort_index()
    return rebuild_total_return_adjustment(frame)


def clean_yahoo_daily_payload(
    payload: bytes,
    *,
    asset_id: str,
    as_of_at: datetime,
) -> pd.DataFrame:
    """Parse Yahoo observations and derive auditable total-return OHLC.

    Yahoo Adj Close is retained only as reconciliation evidence. Canonical
    adjusted OHLC is rebuilt from provider OHLC and declared cash actions.
    """
    if not payload:
        raise ValueError("Yahoo daily payload is empty")
    frame = pd.read_csv(io.BytesIO(payload))
    date_column = "session_date" if "session_date" in frame else "Date"
    required = {date_column, "Open", "High", "Low", "Close", "Adj Close"}
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"Yahoo daily payload is missing columns: {missing}")
    frame[date_column] = pd.to_datetime(frame[date_column], errors="coerce")
    numeric_columns = ["Open", "High", "Low", "Close", "Adj Close"]
    numeric = frame[numeric_columns].apply(pd.to_numeric, errors="coerce")
    usable = frame[date_column].notna() & numeric.notna().all(axis=1)
    frame = frame.loc[usable].copy()
    numeric = numeric.loc[usable]
    if frame.empty:
        raise ValueError("Yahoo daily payload contains no usable OHLC rows")
    if (numeric <= 0).any(axis=None):
        raise ValueError("Yahoo daily payload contains nonpositive OHLC")
    canonical = pd.DataFrame(
        {
            "asset_id": asset_id,
            "session_date": frame[date_column],
            "open_provider_split_adj": numeric["Open"],
            "high_provider_split_adj": numeric["High"],
            "low_provider_split_adj": numeric["Low"],
            "close_provider_split_adj": numeric["Close"],
            "close_raw": numeric["Close"],
            "provider_adj_close_evidence": numeric["Adj Close"],
            "volume_raw": pd.to_numeric(frame.get("Volume"), errors="coerce"),
            "dividend_raw": pd.to_numeric(
                frame.get("Dividends", pd.Series(0.0, index=frame.index)),
                errors="coerce",
            ).fillna(0.0),
            "capital_gain_raw": pd.to_numeric(
                frame.get("Capital Gains", pd.Series(0.0, index=frame.index)),
                errors="coerce",
            ).fillna(0.0),
            "split_ratio_raw": pd.to_numeric(
                frame.get("Stock Splits", pd.Series(0.0, index=frame.index)),
                errors="coerce",
            ).fillna(0.0),
            "source_as_of_at": as_of_at,
        }
    )
    canonical = canonical.drop_duplicates(["asset_id", "session_date"], keep="last")
    canonical = canonical.sort_values(["asset_id", "session_date"], kind="mergesort")
    canonical = canonical.set_index(["asset_id", "session_date"])
    return rebuild_total_return_adjustment(canonical)


def merge_canonical_increment(
    parent: pd.DataFrame | None,
    updates: tuple[pd.DataFrame, ...],
) -> pd.DataFrame:
    if not updates:
        raise ValueError("canonical increment requires at least one update")
    combined_updates = pd.concat(updates).sort_index()
    if combined_updates.index.has_duplicates:
        combined_updates = combined_updates[~combined_updates.index.duplicated(keep="last")]
    if parent is None:
        return rebuild_total_return_adjustment(combined_updates)
    if not isinstance(parent.index, pd.MultiIndex) or tuple(parent.index.names) != (
        "asset_id",
        "session_date",
    ):
        raise ValueError("parent canonical panel has an invalid index")
    retained = parent.loc[~parent.index.isin(combined_updates.index)]
    merged = pd.concat([retained, combined_updates]).sort_index()
    return rebuild_total_return_adjustment(merged)


def rebuild_total_return_adjustment(frame: pd.DataFrame) -> pd.DataFrame:
    """Rebuild full-history total-return OHLC after any action/overlap change."""

    required = {
        "open_provider_split_adj",
        "high_provider_split_adj",
        "low_provider_split_adj",
        "close_provider_split_adj",
        "dividend_raw",
    }
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"canonical action rebuild is missing columns: {missing}")
    rebuilt: list[pd.DataFrame] = []
    for _, asset in frame.groupby(level="asset_id", sort=True):
        asset = asset.sort_index().copy()
        close = pd.to_numeric(asset["close_provider_split_adj"], errors="coerce")
        distributions = pd.to_numeric(asset["dividend_raw"], errors="coerce").fillna(0.0)
        if "capital_gain_raw" in asset:
            distributions = distributions + pd.to_numeric(
                asset["capital_gain_raw"], errors="coerce"
            ).fillna(0.0)
        period_return = (close + distributions).div(close.shift(1)).sub(1.0)
        total_return_index = (1.0 + period_return.fillna(0.0)).cumprod()
        terminal_close = float(close.iloc[-1])
        terminal_index = float(total_return_index.iloc[-1])
        if terminal_close <= 0 or terminal_index <= 0:
            raise ValueError("canonical total-return adjustment has an invalid terminal")
        adjusted_close = total_return_index * (terminal_close / terminal_index)
        factor = adjusted_close.div(close)
        for field in ("open", "high", "low", "close"):
            asset[f"{field}_adj"] = (
                pd.to_numeric(
                    asset[f"{field}_provider_split_adj"], errors="coerce"
                )
                * factor
            )
        asset["adjustment_factor"] = factor
        asset["total_return_index"] = total_return_index
        rebuilt.append(asset)
    result = pd.concat(rebuilt).sort_index()
    if result[["open_adj", "high_adj", "low_adj", "close_adj"]].isna().any(axis=None):
        raise ValueError("canonical total-return adjustment produced missing OHLC")
    return result
