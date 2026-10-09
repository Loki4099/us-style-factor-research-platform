"""Pure parser and raw-first boundary tests; no live provider or database required."""

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from style_rotation.data.ingestion.lake import blob_path
from style_rotation.data.ingestion.providers import capture_http, parse_yahoo_facts
from style_rotation.data.ingestion.repository import MarketBar


def payload(**changes):
    result = {
        "meta": {"symbol": "SPY", "currency": "USD", "exchangeTimezoneName": "America/New_York"},
        "timestamp": [int(datetime(2026, 9, 18, 13, 30, tzinfo=UTC).timestamp())],
        "indicators": {
            "quote": [{"open": [10], "high": [12], "low": [9], "close": [11], "volume": [100]}]
        },
        "events": {"dividends": {"event": {"date": 1789738200, "amount": 1.25}}},
    }
    result.update(changes)
    return json.dumps({"chart": {"result": [result], "error": None}}).encode()


def parse(data):
    return parse_yahoo_facts(
        data,
        listing_sid=uuid.uuid4(),
        symbol="SPY",
        start=date(2026, 9, 1),
        end_exclusive=date(2026, 10, 1),
    )


def test_quote_units_and_event_identity_are_explicit():
    bars, actions = parse(payload())
    assert len(bars) == len(actions) == 1
    assert bars[0].price_basis == "provider_split_normalized"
    assert bars[0].close == Decimal(11)
    assert actions[0].cash_amount == Decimal("1.25")
    assert actions[0].source_event_key == "dividends:event"


@pytest.mark.parametrize(
    "data",
    [
        b"not json",
        payload(
            meta={"symbol": "AAPL", "currency": "USD", "exchangeTimezoneName": "America/New_York"}
        ),
        payload(
            indicators={
                "quote": [
                    {"open": [None], "high": [12], "low": [9], "close": [11], "volume": [100]}
                ]
            }
        ),
        payload(
            indicators={
                "quote": [{"open": [], "high": [12], "low": [9], "close": [11], "volume": [100]}]
            }
        ),
    ],
)
def test_invalid_source_rows_do_not_become_facts(data):
    with pytest.raises((ValueError, KeyError)):
        parse(data)


@pytest.mark.parametrize("status,body", [(429, b"rate limited"), (200, b"bad json"), (200, b"")])
def test_capture_precedes_http_and_parsing_decisions(status, body):
    stored = []

    def capture(raw, **kwargs):
        stored.append(raw)
        return uuid.uuid4()

    response = SimpleNamespace(
        status_code=status, content=body, url="https://example.com", headers={}
    )
    client = SimpleNamespace(get=lambda *a, **k: response)
    capture_http(
        SimpleNamespace(capture=capture),
        client=client,
        url="https://example.com",
        series_key="unparsed",
        subject_key="unknown",
    )
    assert stored[0].payload == body
    assert stored[0].response_metadata["http_status"] == status


@pytest.mark.parametrize("key", ["../escape", "A" * 64, "a" * 63, "a" * 64 + "/escape"])
def test_non_hash_object_keys_are_rejected(key):
    with pytest.raises(ValueError):
        blob_path(key)


def test_nan_and_precision_loss_are_rejected():
    for value in [Decimal("NaN"), Decimal("1.0000000000000000001")]:
        with pytest.raises(ValueError):
            MarketBar(
                uuid.uuid4(),
                date(2026, 9, 18),
                "as_traded",
                "USD",
                value,
                Decimal(12),
                Decimal(9),
                Decimal(11),
                Decimal(100),
            ).validate()
