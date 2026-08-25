from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from style_rotation.data.acquisition import SourceAcquisitionService
from style_rotation.data.providers.snapshots import RawFetch


class _Snapshots:
    def publish(self, item: object) -> object:
        raise AssertionError("publication is not reached in validation tests")


class _Adapter:
    def fetch(self, *_args: object) -> RawFetch:
        now = datetime(2026, 8, 25, tzinfo=UTC)
        return RawFetch(now, now, now, "text/csv", {}, {}, b"")


def _service() -> SourceAcquisitionService:
    service = object.__new__(SourceAcquisitionService)
    service._snapshots = _Snapshots()  # type: ignore[attr-defined]
    service._market = _Adapter()  # type: ignore[attr-defined]
    service._rate = _Adapter()  # type: ignore[attr-defined]
    return service


@pytest.mark.parametrize("series", [("DGS10", "DGS10"), ("DGS2", "dgs2")])
def test_rate_acquisition_accepts_supported_series_case_insensitively(
    monkeypatch: pytest.MonkeyPatch, series: tuple[str, str]
) -> None:
    published: list[tuple[str, str]] = []
    service = _service()
    monkeypatch.setattr(
        service,
        "_publish",
        lambda subject, _fetched, *, series_key: published.append((subject, series_key)),
    )

    service.acquire(
        symbols=(),
        start=date(2000, 1, 1),
        end_inclusive=date(2026, 8, 25),
        include_market=False,
        rate_series_ids=(series[1],),
    )

    assert published == [(series[0], f"{series[0].lower()}_daily")]


def test_rate_acquisition_rejects_unknown_series_before_fetch() -> None:
    with pytest.raises(ValueError, match="Unsupported rate series: SOFR"):
        _service().acquire(
            symbols=(),
            start=date(2000, 1, 1),
            end_inclusive=date(2026, 8, 25),
            include_market=False,
            rate_series_ids=("SOFR",),
        )


def test_market_acquisition_binds_reference_series_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published: list[tuple[str, str]] = []
    service = _service()
    monkeypatch.setattr(
        service,
        "_publish",
        lambda subject, _fetched, *, series_key: published.append((subject, series_key)),
    )

    service.acquire(
        symbols=("^VIX",),
        start=date(2000, 1, 1),
        end_inclusive=date(2026, 8, 25),
        include_rate=False,
        market_series_key="us_market_reference_daily",
    )

    assert published == [("^VIX", "us_market_reference_daily")]
