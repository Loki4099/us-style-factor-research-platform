from __future__ import annotations

from datetime import date
from uuid import UUID

import pandas as pd
from sqlalchemy import create_engine

from style_rotation.v023.factor_materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.v023.market_input_adapter import MarketInputBatch


def _batch() -> MarketInputBatch:
    sessions = pd.date_range("2006-01-02", periods=300, freq="B")
    rows = []
    for asset_index, asset_id in enumerate(("A", "B"), start=1):
        for ordinal, session in enumerate(sessions, start=1):
            close = 50.0 * asset_index + ordinal * 0.1
            rows.append(
                {
                    "asset_id": asset_id,
                    "session_date": session,
                    "open_raw": close - 0.2,
                    "high_raw": close + 0.5,
                    "low_raw": close - 0.5,
                    "close_raw": close,
                    "close_adj": close,
                    "adjustment_factor": 1.0,
                    "volume_raw": 1_000 + ordinal,
                }
            )
    return MarketInputBatch.from_daily_bars(pd.DataFrame(rows))


def test_materializer_projects_selected_outputs_partitions_and_reuses(tmp_path) -> None:
    calls = 0
    batch = _batch()

    def load(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return batch

    service = FactorMaterializationService(
        create_engine("sqlite://"), cache_root=tmp_path, input_loader=load
    )
    service._input_start = lambda *args: date(2006, 1, 2)  # type: ignore[method-assign]
    request = FactorMaterializationRequest(
        dataset_publication_id=UUID(int=1),
        asset_ids=(UUID(int=2), UUID(int=3)),
        asset_type="etf",
        definition_ids=("core.total_return.w5", "qlib.v0_9_7.KMID"),
        evaluation_start=date(2007, 1, 2),
        evaluation_end=date(2007, 2, 23),
    )

    first = service.materialize(request)
    second = service.materialize(request)

    assert calls == 1
    assert not first.reused
    assert second.reused
    assert first.cache_key == second.cache_key
    assert first.definition_count == 2
    assert first.partition_count == 1
    assert first.evaluation_stats is not None
    assert first.evaluation_stats.requested_outputs == 2
    payload = pd.read_parquet(first.cache_directory / "year=2007/factors.parquet")
    assert list(payload.columns) == [
        "asset_id",
        "session_date",
        "core.total_return.w5",
        "qlib.v0_9_7.KMID",
    ]
