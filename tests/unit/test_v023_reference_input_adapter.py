from __future__ import annotations

from uuid import UUID

import pandas as pd
import pytest

from style_rotation.factor.reference_input_adapter import ReferenceMarketBinding


def test_reference_market_binding_rejects_unscoped_or_unknown_fields() -> None:
    with pytest.raises(ValueError, match="include its subject"):
        ReferenceMarketBinding("close_adj", UUID(int=1), UUID(int=2), "close_adj")
    with pytest.raises(ValueError, match="unsupported"):
        ReferenceMarketBinding("SPY.vwap", UUID(int=1), UUID(int=2), "vwap")


def test_xs_materialization_accepts_explicit_reference_revision(tmp_path) -> None:
    from sqlalchemy import create_engine

    from style_rotation.factor.market_input_adapter import MarketInputBatch
    from style_rotation.v023.factor_materialization import (
        FactorMaterializationRequest,
        FactorMaterializationService,
    )

    sessions = pd.date_range("2006-01-02", periods=400, freq="B")
    rows = []
    for asset, base in (("A", 100.0), ("B", 120.0)):
        for ordinal, session in enumerate(sessions):
            close = base + ordinal * 0.05
            rows.append(
                {
                    "asset_id": asset,
                    "session_date": session,
                    "open_raw": close,
                    "high_raw": close + 1,
                    "low_raw": close - 1,
                    "close_raw": close,
                    "close_adj": close,
                    "adjustment_factor": 1.0,
                    "volume_raw": 1000 + ordinal,
                }
            )
    batch = MarketInputBatch.from_daily_bars(pd.DataFrame(rows))
    reference_index = pd.MultiIndex.from_product(
        [["SPY"], sessions], names=["asset_id", "session_date"]
    )
    reference = pd.Series(
        [200.0 + ordinal * 0.03 for ordinal in range(len(sessions))],
        index=reference_index,
    )
    service = FactorMaterializationService(
        create_engine("sqlite://"),
        cache_root=tmp_path,
        input_loader=lambda *args, **kwargs: batch,
        reference_input_loader=lambda *args, **kwargs: {"SPY.close_adj": reference},
    )
    service._input_start = lambda *args: sessions[0].date()  # type: ignore[method-assign]
    request = FactorMaterializationRequest(
        UUID(int=1),
        (UUID(int=2), UUID(int=3)),
        "stock",
        ("xs.XS002_MOM_12_1",),
        sessions[300].date(),
        sessions[-1].date(),
        (ReferenceMarketBinding("SPY.close_adj", UUID(int=4), UUID(int=5), "close_adj"),),
    )

    result = service.materialize(request)
    payload = pd.read_parquet(result.cache_directory / "year=2007/factors.parquet")

    assert result.definition_count == 1
    assert payload["xs.XS002_MOM_12_1"].notna().all()
