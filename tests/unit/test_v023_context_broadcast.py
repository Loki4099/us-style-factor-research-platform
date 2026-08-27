from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from style_rotation.factor.context_broadcast import broadcast_context_to_asset_panel


def _series() -> pd.Series:
    dates = pd.DatetimeIndex(["2026-01-02", "2026-01-05"])
    index = pd.MultiIndex.from_arrays(
        [["__context__", "__context__"], dates],
        names=["asset_id", "session_date"],
    )
    return pd.Series([1.25, np.nan], index=index)


def test_context_broadcast_uses_only_frozen_daily_candidates_without_fill() -> None:
    first, second = uuid.UUID(int=1), uuid.UUID(int=2)
    close = {
        date(2026, 1, 2): datetime(2026, 1, 2, 21, tzinfo=UTC),
        date(2026, 1, 5): datetime(2026, 1, 5, 21, tzinfo=UTC),
    }

    outputs = broadcast_context_to_asset_panel(
        {"context.TEST": _series()},
        candidate_asset_ids_by_date={
            date(2026, 1, 2): frozenset({first, second}),
            date(2026, 1, 5): frozenset({second}),
        },
        asset_keys_by_id={first: "a", second: "b"},
        known_at_by_date=close,
        input_revision="context-cache:abc",
    )

    points = outputs["context.TEST"]
    assert [(item.decision_date, item.asset_key) for item in points] == [
        (date(2026, 1, 2), "a"),
        (date(2026, 1, 2), "b"),
        (date(2026, 1, 5), "b"),
    ]
    assert points[0].signal_value is not None
    assert points[-1].signal_value is None
    assert points[-1].missing_reason == "context.TEST:context_missing"
    assert all(item.known_at == close[item.decision_date] for item in points)


def test_context_broadcast_rejects_asset_axis_source() -> None:
    source = _series().copy()
    source.index = pd.MultiIndex.from_arrays(
        [["asset-a", "asset-a"], source.index.get_level_values(1)],
        names=["asset_id", "session_date"],
    )
    with pytest.raises(ValueError, match="exactly one __context__ axis"):
        broadcast_context_to_asset_panel(
            {"context.TEST": source},
            candidate_asset_ids_by_date={},
            asset_keys_by_id={},
            known_at_by_date={},
            input_revision="context-cache:abc",
        )
