from types import SimpleNamespace

import numpy as np
import pandas as pd

from style_rotation.factor.data_access import native_pool_channel
from style_rotation.model.runtime import _target_arrays


def test_top20_percentage_preserves_missing_and_exact_maturity(monkeypatch):
    import style_rotation.model.runtime as runtime

    monkeypatch.setattr(
        runtime,
        "current_research_method_registry",
        lambda: SimpleNamespace(
            targets=[
                SimpleNamespace(
                    target_key="top20_test",
                    semantics={"label_transform": "average_percentile_at_least_0_8_binary"},
                )
            ]
        ),
    )
    sessions = tuple(pd.bdate_range("2025-01-01", periods=8).date)
    securities = [str(i) for i in range(6)]
    frame = pd.DataFrame(
        [
            {
                "security_sid": s,
                "session_date": d,
                "open_adj": (100 + int(s) * i) if s != "5" or i < 6 else np.nan,
            }
            for i, d in enumerate(sessions)
            for s in securities
        ]
    )
    values, exits, reasons, maturity = _target_arrays(
        frame,
        sessions=sessions,
        row_session_ordinals=np.array([0] * 6 + [7], dtype=np.int32),
        row_security_sids=np.array(securities + ["0"], dtype=object),
        horizon=5,
        lifecycle_events=(),
        session_close_times=np.array(sessions, dtype="datetime64[ns]"),
        target_key="top20_test",
    )
    # Five valid outcomes: average percentiles .2,.4,.6,.8,1; top 20% includes .8.
    np.testing.assert_equal(values[:5], [0, 0, 0, 1, 1])
    assert np.isnan(values[5]) and reasons[5] == "target_outcome_incomplete"
    assert np.isnan(values[6]) and reasons[6] == "target_horizon_incomplete"
    assert exits[0] == maturity[0] == 6


def test_reference_production_mapping_uses_declared_lane_not_investment_market():
    research = SimpleNamespace(
        universe_key="sp500_historical_free_research",
        activation_channel="research_us_stock_sp500_historical",
    )
    production = SimpleNamespace(
        universe_key="sp500_current_production",
        activation_channel="production_us_stock_sp500_current",
    )
    pools = SimpleNamespace(
        list_active=lambda *, profile: (
            (research,) if profile == "research_backtest" else (production,)
        )
    )
    assert (
        native_pool_channel(pools, research.universe_key, "production_current")
        == production.activation_channel
    )


def test_native_route_does_not_materialize_unrelated_pool_states():
    route = SimpleNamespace(universe_key="sp500", activation_channel="selected")
    def expensive(**kwargs):
        raise AssertionError("routing must not materialize all pool state histories")
    pools = SimpleNamespace(list_active_routes=lambda **kwargs: (route,), list_active=expensive)
    assert native_pool_channel(pools, "sp500", "research_backtest") == "selected"
