from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from style_rotation.data.providers.snapshots import RawFetch
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.v023.daily_series_providers import (
    DailySeriesProviderRegistry,
    FredDailySeriesProvider,
    YahooDailySeriesProvider,
)


def _request() -> ProviderFetchRequest:
    return ProviderFetchRequest(
        subject_key="security.spy",
        provider_symbol="SPY",
        start=date(2026, 8, 20),
        end_exclusive=date(2026, 8, 26),
        request_fingerprint="a" * 64,
    )


def _raw() -> RawFetch:
    now = datetime(2026, 8, 26, tzinfo=UTC)
    return RawFetch(now, now, now, "text/csv", {}, {"adapter": "fixture"}, b"x")


class _Yahoo:
    called: tuple[str, date, date] | None = None

    def fetch(self, symbol: str, start: date, end: date) -> RawFetch:
        self.called = (symbol, start, end)
        return _raw()


class _Fred:
    called: tuple[str, date, date] | None = None

    def fetch(self, symbol: str, start: date, end: date) -> RawFetch:
        self.called = (symbol, start, end)
        return _raw()


def test_provider_adapters_preserve_range_semantics() -> None:
    yahoo_adapter = _Yahoo()
    yahoo = YahooDailySeriesProvider(yahoo_adapter)  # type: ignore[arg-type]
    assert yahoo.fetch(_request()).payload == b"x"
    assert yahoo_adapter.called == ("SPY", date(2026, 8, 20), date(2026, 8, 26))

    fred_adapter = _Fred()
    fred = FredDailySeriesProvider(fred_adapter)  # type: ignore[arg-type]
    assert fred.fetch(_request()).payload == b"x"
    assert fred_adapter.called == ("SPY", date(2026, 8, 20), date(2026, 8, 25))


def test_provider_registry_is_explicit_and_fail_closed() -> None:
    provider = YahooDailySeriesProvider(_Yahoo())  # type: ignore[arg-type]
    registry = DailySeriesProviderRegistry((provider,))
    assert registry.provider("yahoo_yfinance") is provider
    with pytest.raises(LookupError, match="not configured"):
        registry.provider("missing")
