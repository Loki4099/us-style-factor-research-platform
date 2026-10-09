from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from style_rotation.experiment.backtest_runtime import (
    BacktestRuntimeError,
    _require_frozen_evidence,
    _require_trade_restriction_evidence,
    _result_sessions,
)
from style_rotation.experiment.execution_constraints import (
    build_execution_constraint_index,
    can_enter,
    can_exit,
    has_frozen_evidence,
    has_trade_restriction_evidence,
)
from style_rotation.experiment.window import resolve_readiness_window


@pytest.mark.parametrize("kind", ["cash_merger", "stock_merger", "delisting"])
def test_terminal_stale_buy_is_rejected_without_extending_frozen_holding(kind):
    last, settled = date(2018, 11, 27), date(2018, 11, 28)
    sid = "AET-fixture"
    event = SimpleNamespace(
        security_sid=sid, event_type=kind, last_trading_session=last, settlement_session=settled
    )
    legacy = SimpleNamespace(
        security_sid=sid,
        effective_from=settled,
        effective_to=None,
        is_tradable=False,
        reason_codes=("terminated",),
        valuation_state="last_quote",
    )
    context = SimpleNamespace(security_asset_states=(legacy,), lifecycle_events=(event,))
    index = build_execution_constraint_index(context)
    after = settled + timedelta(days=1)
    assert not can_enter(index, sid, after) and not can_exit(index, sid, after)
    assert has_trade_restriction_evidence(index, sid, after, side="buy")
    _require_trade_restriction_evidence(context, sid, after, side="buy", index=index)
    assert has_frozen_evidence(index, sid, settled)
    assert not has_frozen_evidence(index, sid, after)
    with pytest.raises(BacktestRuntimeError, match="lacks_evidence"):
        _require_frozen_evidence(context, sid, after, index=index)


def test_no_terminal_evidence_does_not_manufacture_buy_restriction():
    context = SimpleNamespace(security_asset_states=(), lifecycle_events=())
    index = build_execution_constraint_index(context)
    assert not has_trade_restriction_evidence(index, "unknown", date(2018, 11, 29), side="buy")


def test_cn_holiday_requested_dates_preserved_effective_calendar_used():
    days = (
        date(2025, 9, 29),
        date(2025, 9, 30),
        date(2025, 10, 9),
        date(2025, 10, 10),
        date(2025, 10, 13),
    )
    window, effective = resolve_readiness_window(
        sessions=days,
        start_qualified=((True,) * len(days),),
        benchmark_days=days,
        factor_history_sessions=0,
        requested_start=date(2025, 10, 1),
        requested_end=date(2025, 10, 12),
    )
    assert window.requested_start == date(2025, 10, 1)
    assert window.requested_end == date(2025, 10, 12)
    assert effective == days[2:4]
    context = SimpleNamespace(calendar_keys=("XSHG",), window=window)
    calendar = pd.DataFrame(dict(calendar_key=["XSHG"] * len(days), session_date=days))
    assert _result_sessions(calendar, context=context, strategy=None) == effective
    with pytest.raises(BacktestRuntimeError, match="not_covered"):
        _result_sessions(calendar[calendar.session_date != days[2]], context=context, strategy=None)
    with pytest.raises(ValueError, match="outside_ready_coverage"):
        resolve_readiness_window(
            sessions=days,
            start_qualified=((True,) * len(days),),
            benchmark_days=days,
            factor_history_sessions=0,
            requested_start=date(2025, 1, 1),
        )


def test_cash_settlement_then_stale_target_does_not_rebuy_or_abort():
    from uuid import UUID

    from style_rotation.experiment.backtest_runtime import (
        _benchmark_panel,
        _market_panel,
        _simulate,
    )
    from style_rotation.strategy.runtime import StrategyTargetDecision, StrategyTargetPosition

    sid = UUID(int=19)
    days = tuple(date(2018, 11, 26) + timedelta(days=i) for i in range(4))
    event = SimpleNamespace(
        security_sid=sid,
        event_type="cash_merger",
        last_trading_session=days[1],
        settlement_session=days[2],
        settlement_document={
            "settlement_leg_count": 1,
            "settlement_legs": [
                {
                    "leg_kind": "cash",
                    "currency": "USD",
                    "valuation_policy": "fixed_cash",
                    "target_security_id": None,
                    "quantity_per_source_share": None,
                    "cash_amount_per_source_share": "100",
                }
            ],
        },
    )
    context = SimpleNamespace(security_asset_states=(), lifecycle_events=(event,))
    target = StrategyTargetDecision(
        days[0],
        days[1],
        1,
        1,
        1.0,
        1,
        (),
        (StrategyTargetPosition(sid, 1.0, 1, 1.0, 1.0, False),),
        0.0,
    )
    quotes = pd.DataFrame(
        dict(
            security_sid=[str(sid)] * 2,
            session_date=days[:2],
            open_adj=[1.0, 1.0],
            close_adj=[1.0, 1.0],
            close_as_traded=[100.0, 100.0],
        )
    )
    benchmark = pd.DataFrame(
        dict(
            security_sid=[str(UUID(int=99))] * 4,
            session_date=days,
            open_adj=[1.0] * 4,
            close_adj=[1.0] * 4,
        )
    )
    path, trades, holdings = _simulate(
        context=context,
        strategy=SimpleNamespace(decisions=(target,), target_dataset_id=UUID(int=20)),
        sessions=days,
        market=_market_panel(quotes),
        benchmark=_benchmark_panel(benchmark),
        cost_bps=0,
        experiment_run_id=UUID(int=21),
        defense=None,
        reserve_rates=None,
        settlement_currency="USD",
    )
    assert trades.execution_session.tolist() == [days[1]]
    assert trades.side.tolist() == ["buy"]
    assert len(path) == 4 and path.net_nav.tolist() == pytest.approx([1.0] * 4)
    assert not ((holdings.session_date > days[2]) & (holdings.security_sid == str(sid))).any()
    assert "lifecycle_settlement_applied" in path.iloc[2].execution_constraint_reason
