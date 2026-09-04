from __future__ import annotations

import csv
import io
from datetime import timedelta

import pandas as pd


def parse_fred_rate_payload(
    payload: bytes,
    *,
    series_key: str,
    provider_series_id: str,
) -> pd.DataFrame:
    """Normalize one frozen FRED CSV without filling or dropping missing rows."""

    if not series_key or series_key.strip() != series_key:
        raise ValueError("FRED series_key must be nonempty and normalized")
    if not provider_series_id or provider_series_id.strip() != provider_series_id:
        raise ValueError("FRED provider series id must be nonempty and normalized")
    try:
        reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
        if not reader.fieldnames:
            raise ValueError("FRED CSV header is absent")
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as error:
        raise ValueError("FRED CSV payload is invalid") from error
    if not rows:
        raise ValueError("FRED CSV contains no observations")

    normalized: list[dict[str, object]] = []
    for ordinal, row in enumerate(rows, start=2):
        raw_date = (row.get("observation_date") or row.get("DATE") or "").strip()
        value_column = (
            provider_series_id
            if provider_series_id in row
            else "VALUE"
            if "VALUE" in row
            else None
        )
        if value_column is None:
            raise ValueError("FRED CSV omits the declared value column")
        raw_value = (row.get(value_column) or "").strip()
        try:
            observation_date = pd.Timestamp(raw_date).date()
        except (TypeError, ValueError) as error:
            raise ValueError(f"FRED row {ordinal} has an invalid observation date") from error
        if not raw_date:
            raise ValueError(f"FRED row {ordinal} omits its observation date")
        if raw_value in {"", "."}:
            annual_rate_percent: float | None = None
        else:
            try:
                annual_rate_percent = float(raw_value)
            except ValueError as error:
                raise ValueError(f"FRED row {ordinal} has an invalid rate") from error
            if annual_rate_percent <= -100:
                raise ValueError("FRED annual rate must be greater than -100 percent")
        normalized.append(
            {
                "series_key": series_key,
                "observation_date": observation_date,
                "available_date": observation_date + timedelta(days=1),
                "annual_rate_percent": annual_rate_percent,
            }
        )
    frame = pd.DataFrame(normalized)
    if frame.duplicated(["series_key", "observation_date"]).any():
        raise ValueError("FRED CSV contains duplicate observations")
    frame["observation_date"] = pd.to_datetime(frame["observation_date"])
    frame["available_date"] = pd.to_datetime(frame["available_date"])
    frame["annual_rate_percent"] = pd.to_numeric(
        frame["annual_rate_percent"], errors="coerce"
    )
    return frame.set_index(["series_key", "observation_date"]).sort_index()
