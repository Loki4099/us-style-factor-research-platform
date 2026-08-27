from __future__ import annotations

from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from style_rotation.factor.market_input_adapter import (
    MarketInputBatch,
    qlib_adjusted_volume,
)


def _bars() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "asset_id": ["A", "A", "B", "B"],
            "session_date": ["2026-01-02", "2026-01-05"] * 2,
            "open_raw": [50, 51, 100, 102],
            "high_raw": [52, 53, 104, 106],
            "low_raw": [49, 50, 98, 100],
            "close_raw": [51, 52, 102, 104],
            "close_adj": [102, 104, 51, 52],
            "adjustment_factor": [2, 2, 0.5, 0.5],
            "volume_raw": [1000, 1200, 2000, 2400],
        }
    )


def test_stage0_adapter_builds_explicit_price_and_volume_views() -> None:
    batch = MarketInputBatch.from_daily_bars(_bars())
    first_a = ("A", pd.Timestamp("2026-01-02"))
    first_b = ("B", pd.Timestamp("2026-01-02"))

    assert batch.row_count == 4
    assert batch.asset_count == 2
    assert batch.inputs["open_adj"].loc[first_a] == 100.0
    assert batch.inputs["open_adj"].loc[first_b] == 50.0
    assert batch.inputs["volume_provider_split_normalized"].loc[first_a] == 1000.0
    assert batch.inputs["volume_qlib_adjusted"].loc[first_a] == 500.0
    assert batch.inputs["volume_qlib_adjusted"].loc[first_b] == 4000.0


def test_stage0_adapter_rejects_identity_drift_and_duplicate_rows() -> None:
    invalid = _bars()
    invalid.loc[0, "close_adj"] = 999
    with pytest.raises(ValueError, match="close_adj does not equal"):
        MarketInputBatch.from_daily_bars(invalid)

    duplicate = pd.concat([_bars(), _bars().iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        MarketInputBatch.from_daily_bars(duplicate)


def test_qlib_volume_scalar_requires_positive_adjustment_factor() -> None:
    assert qlib_adjusted_volume(Decimal("1000"), Decimal("2")) == Decimal("500")
    with pytest.raises(ValueError, match="positive"):
        qlib_adjusted_volume(Decimal("1000"), Decimal("0"))


def test_split_adjusted_close_uses_future_splits_and_excludes_distributions() -> None:
    bars = _bars().copy()
    bars["asset_id"] = "A"
    bars["session_date"] = pd.date_range("2020-08-27", periods=4, freq="D")
    bars["close_raw"] = [100.0, 104.0, 26.0, 27.0]
    bars["adjustment_factor"] = 1.0
    bars["close_adj"] = bars["close_raw"]
    bars["split_ratio"] = [0.0, 0.0, 4.0, 0.0]

    batch = MarketInputBatch.from_daily_bars(bars)

    np.testing.assert_allclose(
        batch.inputs["close_split_adjusted"].to_numpy(),
        [25.0, 26.0, 26.0, 27.0],
    )
    np.testing.assert_allclose(
        batch.inputs["close_adj"].to_numpy(), bars["close_raw"].to_numpy()
    )
