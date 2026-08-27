from __future__ import annotations

import numpy as np
import pandas as pd

from style_rotation.factor.context_input_adapter import _context_series, _eligible_panel


def test_context_series_aligns_sparse_reference_data_to_sessions() -> None:
    sessions = pd.DatetimeIndex(["2026-05-22", "2026-05-26", "2026-05-27"])
    frame = pd.DataFrame(
        {"session_date": ["2026-05-22", "2026-05-27"], "value": [4.0, 4.2]}
    )

    result = _context_series(frame, sessions)

    assert result.index.names == ["asset_id", "session_date"]
    assert set(result.index.get_level_values("asset_id")) == {"__context__"}
    assert result.iloc[0] == 4.0
    assert np.isnan(result.iloc[1])
    assert result.iloc[2] == 4.2


def test_eligible_panel_preserves_member_axis_and_precomputed_returns() -> None:
    frame = pd.DataFrame(
        {
            "asset_id": ["B", "A", "A"],
            "session_date": ["2026-01-02", "2026-01-02", "2026-01-05"],
            "close_adj": [20.0, 10.0, 11.0],
            "log_return_1d": [0.2, 0.1, 0.095],
        }
    )

    result = _eligible_panel(frame)

    assert tuple(result) == (
        "eligible_universe.close_adj",
        "eligible_universe.log_return_1d",
    )
    assert list(result["eligible_universe.close_adj"].index.get_level_values(0)) == [
        "A",
        "A",
        "B",
    ]
    assert result["eligible_universe.log_return_1d"].iloc[1] == 0.095
