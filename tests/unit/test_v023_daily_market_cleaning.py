from __future__ import annotations

from datetime import UTC, datetime

from style_rotation.v023.daily_market_cleaning import (
    clean_yahoo_daily_payload,
    merge_canonical_increment,
)


def test_cleaning_rebuilds_total_return_without_consuming_provider_adj_close() -> None:
    payload = (
        b"session_date,Open,High,Low,Close,Adj Close,Volume,Dividends,Stock Splits\n"
        b"2026-08-24,100,110,90,100,50,1000,0,2\n"
        b"2026-08-25,102,112,92,102,102,1100,2,0\n"
    )
    frame = clean_yahoo_daily_payload(
        payload,
        asset_id="spy",
        as_of_at=datetime(2026, 8, 26, tzinfo=UTC),
    )

    first = frame.iloc[0]
    assert round(first["close_adj"], 6) == 98.076923
    assert first["close_adj"] != first["provider_adj_close_evidence"]
    assert frame.iloc[-1]["close_adj"] == 102
    assert first["close_raw"] == 100
    assert first["split_ratio_raw"] == 2


def test_increment_overlap_replaces_only_matching_asset_sessions() -> None:
    first = clean_yahoo_daily_payload(
        (
            b"session_date,Open,High,Low,Close,Adj Close,Volume\n"
            b"2026-08-24,100,101,99,100,100,1\n"
            b"2026-08-25,101,102,100,101,101,1\n"
        ),
        asset_id="spy",
        as_of_at=datetime(2026, 8, 25, tzinfo=UTC),
    )
    revised = clean_yahoo_daily_payload(
        (
            b"session_date,Open,High,Low,Close,Adj Close,Volume\n"
            b"2026-08-25,201,202,200,201,201,2\n"
        ),
        asset_id="spy",
        as_of_at=datetime(2026, 8, 26, tzinfo=UTC),
    )

    merged = merge_canonical_increment(first, (revised,))
    assert len(merged) == 2
    assert merged.loc[("spy", "2026-08-25"), "close_adj"] == 201
