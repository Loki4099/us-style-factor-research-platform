from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.refresh.cleaning import (
    build_total_return_panel,
    merge_canonical_increment,
)

LISTING_SID = str(uuid.uuid5(uuid.NAMESPACE_URL, "test-listing:spy"))
SECURITY_SID = str(uuid.uuid5(uuid.NAMESPACE_URL, "test-security:spy"))
CATALOG = DataContractsCatalog.model_validate_json(
    Path("v0.24/catalogs/data_contracts.v0.24.0.json").read_text(encoding="utf-8")
)


def _panel(
    sessions: list[str],
    closes: list[float],
    *,
    dividends: list[float] | None = None,
    security_sid: str = SECURITY_SID,
) -> pd.DataFrame:
    count = len(sessions)
    frame = pd.DataFrame(
        {
            "listing_sid": [LISTING_SID] * count,
            "security_sid": [security_sid] * count,
            "session_date": pd.to_datetime(sessions),
            "currency": ["USD"] * count,
            "open_provider_split_normalized": closes,
            "high_provider_split_normalized": [value + 1.0 for value in closes],
            "low_provider_split_normalized": [value - 1.0 for value in closes],
            "close_provider_split_normalized": closes,
            "close_as_traded": closes,
            "provider_adj_close_evidence": [value / 2.0 for value in closes],
            "volume_provider_split_normalized": [1_000.0] * count,
            "cash_dividend": dividends or [0.0] * count,
            "capital_gain_distribution": [0.0] * count,
            "split_ratio": [0.0] * count,
            "source_as_of_at": [datetime(2026, 8, 26, tzinfo=UTC)] * count,
            "source_row_fingerprint": ["a" * 64] * count,
        }
    )
    return frame.set_index(["listing_sid", "session_date"])


def test_panel_uses_listing_identity_and_ignores_provider_adjusted_close() -> None:
    frame = build_total_return_panel(
        _panel(
            ["2026-08-24", "2026-08-25"],
            [100.0, 102.0],
            dividends=[0.0, 2.0],
        )
    )

    assert tuple(frame.index.names) == ("listing_sid", "session_date")
    assert frame.iloc[0]["close_adj"] == 1.0
    assert frame.iloc[-1]["close_adj"] == pytest.approx(1.04)
    assert "provider_adj_close_evidence" not in frame


def test_market_cleaner_output_exactly_matches_the_unique_dataset_schema() -> None:
    frame = build_total_return_panel(_panel(["2026-08-24"], [100.0]))
    contract = next(item for item in CATALOG.datasets if item.key == "market_daily_bar")

    assert set(frame.reset_index().columns) == {item.name for item in contract.fields}


def test_increment_overlap_rebuilds_the_listing_without_tail_rescaling() -> None:
    parent = build_total_return_panel(
        _panel(["2026-08-24", "2026-08-25"], [100.0, 101.0])
    )
    revised = build_total_return_panel(_panel(["2026-08-25"], [201.0]))

    merged = merge_canonical_increment(parent, (revised,))

    assert len(merged) == 2
    assert merged.iloc[0]["close_adj"] == 1.0
    assert merged.iloc[-1]["close_adj"] == pytest.approx(2.01)


def test_listing_cannot_map_to_multiple_security_identities() -> None:
    first = _panel(["2026-08-24"], [100.0])
    second = _panel(
        ["2026-08-25"],
        [101.0],
        security_sid=str(uuid.uuid4()),
    )

    with pytest.raises(ValueError, match="multiple Security identities"):
        build_total_return_panel(pd.concat([first, second]))
