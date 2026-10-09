"""Small raw-first provider boundary. Parsing is explicitly a separate operation."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from style_rotation.data.ingestion.repository import CorporateAction, IngestionRepository, MarketBar
from style_rotation.data.providers.snapshots import RawFetch


def capture_http(
    repo: IngestionRepository, *, client: Any, url: str, series_key: str, subject_key: str
) -> tuple[uuid.UUID, RawFetch, int]:
    requested = datetime.now(UTC)
    response = client.get(url, timeout=30)
    fetched = datetime.now(UTC)
    raw = RawFetch(
        requested,
        fetched,
        fetched,
        response.headers.get("content-type", "application/octet-stream").split(";")[0],
        {"url": url},
        {
            "http_status": int(response.status_code),
            "final_url": str(response.url),
            "headers": {
                k.lower(): v
                for k, v in response.headers.items()
                if k.lower() in {"content-type", "etag", "last-modified", "date", "retry-after"}
            },
        },
        bytes(response.content),
    )
    snapshot = repo.capture(raw, series_key=series_key, subject_key=subject_key)
    # Includes 404, 429, empty or malformed responses, with no parser precondition.
    return snapshot, raw, int(response.status_code)


def capture_recent_http(repo, *, client, url, series_key, subject_key,
                        max_age=timedelta(hours=6)):
    """Reuse a successful verified observation for bounded quality-error retries."""
    from sqlalchemy import text

    with repo.transaction() as connection:
        row = connection.execute(text("""
            SELECT * FROM data.source_snapshot
            WHERE series_key=:series AND subject_key=:subject
              AND request_parameters->>'url'=:url
              AND response_metadata->>'http_status'='200'
              AND fetched_at>=:cutoff ORDER BY fetched_at DESC LIMIT 1
        """), dict(series=series_key, subject=subject_key, url=url,
                    cutoff=datetime.now(UTC)-max_age)).mappings().first()
    if row is not None:
        payload = repo.lake.read(row["content_hash"])
        import hashlib
        if len(payload) != row["byte_count"] or hashlib.sha256(payload).hexdigest() != row["content_hash"]:
            raise ValueError("holding_tail_raw_reuse_integrity_failed")
        return row["snapshot_id"], RawFetch(
            row["requested_at"], row["fetched_at"], row["as_of_at"], row["media_type"],
            row["request_parameters"], row["response_metadata"], payload), 200
    return capture_http(repo, client=client, url=url, series_key=series_key,
                        subject_key=subject_key)


def parse_yahoo_facts(
    payload: bytes, *, listing_sid: uuid.UUID, symbol: str, start: date, end_exclusive: date
) -> tuple[list[MarketBar], list[CorporateAction]]:
    chart = json.loads(payload, parse_float=Decimal)["chart"]
    if chart.get("error"):
        raise ValueError("provider returned a chart error")
    result = chart["result"][0]
    meta = result["meta"]
    if meta["symbol"].upper() != symbol.upper():
        raise ValueError("provider symbol does not match requested asset")
    timezone = ZoneInfo(meta["exchangeTimezoneName"])
    quotes = result["indicators"]["quote"][0]
    timestamps = result.get("timestamp", [])
    if not timestamps:
        raise ValueError("no market rows")
    if any(
        len(quotes[key]) != len(timestamps) for key in ("open", "high", "low", "close", "volume")
    ):
        raise ValueError("inconsistent quote array lengths")
    bars = []
    seen = set()
    for i, stamp in enumerate(timestamps):
        session = datetime.fromtimestamp(stamp, UTC).astimezone(timezone).date()
        if not start <= session < end_exclusive:
            continue
        if session in seen:
            raise ValueError("duplicate quote session")
        seen.add(session)
        values = {key: quotes[key][i] for key in ("open", "high", "low", "close", "volume")}
        if any(value is None for value in values.values()):
            # Missing rows need an explicit quality/gap decision, never silent deletion.
            raise ValueError(f"missing quote field on {session}")
        bar = MarketBar(
            listing_sid,
            session,
            "provider_split_normalized",
            meta["currency"],
            **{key: Decimal(str(value)) for key, value in values.items()},
        )
        bar.validate()
        bars.append(bar)
    actions = []
    kinds = {
        "dividends": "cash_dividend",
        "capitalGains": "capital_gain_distribution",
        "splits": "split",
    }
    for category, kind in kinds.items():
        for event_key, event in result.get("events", {}).get(category, {}).items():
            session = datetime.fromtimestamp(event["date"], UTC).astimezone(timezone).date()
            if not start <= session < end_exclusive:
                continue
            amount = Decimal(str(event["amount"])) if kind != "split" else None
            ratio = (
                Decimal(str(event["numerator"])) / Decimal(str(event["denominator"]))
                if kind == "split"
                else None
            )
            action = CorporateAction(
                listing_sid,
                f"{category}:{event_key}",
                kind,
                session,
                amount,
                meta["currency"] if amount is not None else None,
                ratio,
            )
            action.validate()
            actions.append(action)
    if not bars:
        raise ValueError("no quotes inside requested window")
    return bars, actions
