from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Protocol

from sqlalchemy import Engine

from style_rotation.data.providers.snapshots import RawFetch, snapshot_key
from style_rotation.data.service import SourceSnapshotService

_SERIES_VERSIONS = {
    "us_listing_daily_ohlcv": 1,
    "us_market_reference_daily": 2,
    "dgs3mo_daily": 1,
    "dgs10_daily": 1,
    "dgs2_daily": 1,
}


class MarketSnapshotAdapter(Protocol):
    def fetch(self, symbol: str, start: date, end_exclusive: date) -> RawFetch: ...


class RateSnapshotAdapter(Protocol):
    def fetch(self, series_id: str, start: date, end_inclusive: date) -> RawFetch: ...


@dataclass(frozen=True, slots=True)
class AcquiredSnapshot:
    subject: str
    artifact_id: str
    semantic_fingerprint: str
    content_hash: str
    reused: bool
    raw_size_bytes: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class SourceAcquisitionService:
    def __init__(
        self,
        engine: Engine,
        market_adapter: MarketSnapshotAdapter,
        rate_adapter: RateSnapshotAdapter,
    ) -> None:
        self._snapshots = SourceSnapshotService(engine)
        self._market = market_adapter
        self._rate = rate_adapter

    def acquire(
        self,
        *,
        symbols: tuple[str, ...],
        start: date,
        end_inclusive: date,
        include_market: bool = True,
        include_rate: bool = True,
        rate_series_ids: tuple[str, ...] = ("DGS3MO",),
        market_series_key: str = "us_listing_daily_ohlcv",
    ) -> tuple[AcquiredSnapshot, ...]:
        if start > end_inclusive:
            raise ValueError("Acquisition start must not be after end")
        if include_market and not symbols:
            raise ValueError("At least one market symbol is required")
        if len(symbols) != len(set(symbols)):
            raise ValueError("Market symbols must be unique")
        normalized_rates = tuple(item.upper() for item in rate_series_ids)
        if include_rate and not normalized_rates:
            raise ValueError("At least one rate series is required")
        if len(normalized_rates) != len(set(normalized_rates)):
            raise ValueError("Rate series must be unique")
        supported_rates = {"DGS3MO", "DGS10", "DGS2"}
        unsupported_rates = sorted(set(normalized_rates).difference(supported_rates))
        if unsupported_rates:
            raise ValueError(f"Unsupported rate series: {', '.join(unsupported_rates)}")
        if market_series_key not in {
            "us_listing_daily_ohlcv",
            "us_market_reference_daily",
        }:
            raise ValueError(f"Unsupported market series: {market_series_key}")
        results: list[AcquiredSnapshot] = []
        if include_market:
            fetch_many = getattr(self._market, "fetch_many", None)
            fetched_items = (
                fetch_many(symbols, start, end_inclusive + timedelta(days=1))
                if callable(fetch_many) and len(symbols) > 1
                else tuple(
                    (symbol, self._market.fetch(symbol, start, end_inclusive + timedelta(days=1)))
                    for symbol in symbols
                )
            )
            for symbol, fetched in fetched_items:
                results.append(
                    self._publish(
                        symbol,
                        fetched,
                        series_key=market_series_key,
                    )
                )
        if include_rate:
            for series_id in normalized_rates:
                fetched = self._rate.fetch(series_id, start, end_inclusive)
                results.append(
                    self._publish(series_id, fetched, series_key=f"{series_id.lower()}_daily")
                )
        return tuple(results)

    def _publish(self, subject: str, fetched: RawFetch, *, series_key: str) -> AcquiredSnapshot:
        key = snapshot_key(subject, fetched.fetched_at)
        try:
            series_version = _SERIES_VERSIONS[series_key]
        except KeyError as error:
            raise ValueError(f"Unsupported data-contract series: {series_key}") from error
        published = self._snapshots.publish(
            fetched.snapshot_input(
                series_key=series_key,
                series_version=series_version,
                snapshot_key=key,
            )
        )
        return AcquiredSnapshot(
            subject=subject,
            artifact_id=str(published.artifact_id),
            semantic_fingerprint=published.semantic_fingerprint,
            content_hash=published.content_hash,
            reused=published.reused,
            raw_size_bytes=len(fetched.payload),
        )
