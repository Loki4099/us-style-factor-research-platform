from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.references import parse_yahoo_reference_payload

CATALOG = DataContractsCatalog.model_validate_json(
    Path("v0.24/catalogs/data_contracts.v0.24.0.json").read_text(encoding="utf-8")
)


def _payload(*, duplicate: bool = False) -> bytes:
    first = int(datetime(2026, 7, 1, 14, 30, tzinfo=UTC).timestamp())
    second = first if duplicate else int(
        datetime(2026, 7, 2, 14, 30, tzinfo=UTC).timestamp()
    )
    return json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "symbol": "^VIX",
                            "exchangeTimezoneName": "America/New_York",
                        },
                        "timestamp": [first, second],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [16, 17],
                                    "high": [18, 18],
                                    "low": [15, 16],
                                    "close": [17, 17.5],
                                    "volume": [None, 0],
                                }
                            ],
                            "adjclose": [{"adjclose": [999, 999]}],
                        },
                    }
                ],
                "error": None,
            }
        },
        separators=(",", ":"),
    ).encode()


def test_reference_output_exactly_matches_the_unique_dataset_schema() -> None:
    frame = parse_yahoo_reference_payload(
        _payload(),
        series_key="vix",
        provider_symbol="^VIX",
        source_as_of_at=datetime(2026, 7, 3, tzinfo=UTC),
    ).reset_index()
    contract = next(item for item in CATALOG.datasets if item.key == "reference_market_daily")

    assert list(frame.columns) == [field.name for field in contract.fields]
    assert frame["close_reference"].tolist() == [17.0, 17.5]
    assert "provider_adj_close_evidence" not in frame


def test_reference_parser_rejects_identity_and_session_conflicts() -> None:
    with pytest.raises(ValueError, match="symbol differs"):
        parse_yahoo_reference_payload(
            _payload(),
            series_key="vix",
            provider_symbol="SPX",
            source_as_of_at=datetime(2026, 7, 3, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="duplicate"):
        parse_yahoo_reference_payload(
            _payload(duplicate=True),
            series_key="vix",
            provider_symbol="^VIX",
            source_as_of_at=datetime(2026, 7, 3, tzinfo=UTC),
        )
