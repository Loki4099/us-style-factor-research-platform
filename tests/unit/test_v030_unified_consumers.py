from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pandas as pd

from style_rotation.data.asset_availability import (
    AssetAvailability,
    AssetAvailabilityRead,
    AssetAvailabilityReference,
    AssetStatusInterval,
    AssetStatusReference,
)
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import MemberInterval, MembershipReference
from style_rotation.experiment.execution_constraints import (
    build_execution_constraint_index,
    can_enter,
    can_exit,
    has_frozen_evidence,
    is_tradable,
)
from style_rotation.experiment.unified_eligibility import (
    ResolvedInvestmentEligibility,
    qualify_investment,
)
from style_rotation.factor.input import _security_market
from style_rotation.model.runtime import _eligible_grid
from style_rotation.strategy.framework_runtime import eligible_subjects_on_session
from style_rotation.strategy.runtime import _eligible_for_schedule

A, U = UUID(int=1), UUID(int=2)
D = tuple(date(2026, 1, 1) + timedelta(days=i) for i in range(8))


def context():
    known = datetime(2026, 9, 30, tzinfo=UTC)
    member = MembershipReference(
        U, UUID(int=3), "a" * 64, D[0], D[-1], known, (MemberInterval(A, D[2], D[5]),)
    )
    selected = InvestmentScope("historical_pool", U).timeline(
        None, start=D[0], end=D[-1], membership_reference=member
    )
    status = AssetStatusReference(
        A,
        "test",
        UUID(int=4),
        "b" * 64,
        known,
        (
            AssetStatusInterval(D[0], D[3], True, True, True, False, None, ()),
            AssetStatusInterval(D[3], D[4], True, True, False, False, None, ("suspended",)),
            AssetStatusInterval(D[4], D[6], True, True, True, False, None, ()),
        ),
    )
    ref = AssetAvailabilityReference(A, None, status)
    available = AssetAvailability(A, ref.fingerprint, D, D[:3] + D[4:6])
    item = AssetAvailabilityRead(ref, available, D, D[6:], ())
    q = qualify_investment(
        selected, (available,), sessions=D, factor_history_sessions=1, model_readiness_sessions=0
    )
    # Deliberately contradictory legacy freeze must not override unified evidence.
    legacy = SimpleNamespace(
        security_sid=A,
        instrument_family="stock",
        population_available=False,
        is_tradable=False,
        is_member=False,
        effective_from=D[0],
        effective_to=None,
        reason_codes=("research_data_quarantine",),
        valuation_state="frozen",
    )
    return SimpleNamespace(
        unified_investment=ResolvedInvestmentEligibility(q, (item,)),
        security_asset_states=(legacy,),
        lifecycle_events=(),
        market_execution_environment_key=None,
        window=SimpleNamespace(input_history_start=D[0], result_end_session=D[-1]),
    )


def test_model_strategy_and_framework_share_dated_candidates():
    ctx = context()
    dates, securities = _eligible_grid(ctx, D)
    assert pd.to_datetime(dates).date.tolist() == [D[2], D[4]]
    assert list(securities) == [str(A), str(A)]
    schedule = SimpleNamespace(
        decisions=tuple(SimpleNamespace(decision_session=d) for d in (D[2], D[4]))
    )
    assert _eligible_for_schedule(
        ctx, schedule, applicable_instrument_families=frozenset({"stock"})
    ) == {D[2]: frozenset({A}), D[4]: frozenset({A})}
    inputs = SimpleNamespace(context=ctx)
    assert eligible_subjects_on_session(inputs, D[2]) == {str(A)}
    for day in (D[0], D[3], D[5], D[7]):
        assert eligible_subjects_on_session(inputs, day) == set()


def test_exit_does_not_require_membership_and_unknown_is_not_trade_permission():
    index = build_execution_constraint_index(context())
    assert can_enter(index, str(A), D[2])
    assert not can_enter(index, str(A), D[5])
    assert can_exit(index, str(A), D[5])
    assert not is_tradable(index, str(A), D[3])
    assert has_frozen_evidence(index, str(A), D[3])
    assert not can_exit(index, str(A), D[7])
    assert not can_enter(index, str(UUID(int=999)), D[2])
    assert not has_frozen_evidence(index, str(A), D[7])
    assert not has_frozen_evidence(index, str(A), D[2])


def test_factor_warmup_keeps_preentry_sessions_and_gap_rows():
    ctx = context()
    days = pd.DatetimeIndex(D)
    grid = pd.MultiIndex.from_product([[str(A)], days], names=["security_sid", "session_date"])
    frame = pd.DataFrame({"close_adj": [10.0] * len(D)}, index=grid).drop((str(A), days[3]))
    local, known = _security_market(
        frame,
        calendar_sessions=days,
        calendar_close=pd.Series(days.tz_localize("UTC"), index=days),
        context=ctx,
        applicable_asset_types=frozenset({"stock"}),
    )
    assert len(local) == len(D)
    assert local.loc[(str(A), days[0]), "close_adj"] == 10
    assert pd.isna(local.loc[(str(A), days[3]), "close_adj"])
    assert not known.isna().any()


def test_unified_trade_gate_preserves_directional_limits_and_terminal_events():
    from dataclasses import replace

    from style_rotation.experiment.market import cn_domestic_equity_etf_v1

    index = build_execution_constraint_index(context())
    reference = index.unified_status[str(A)]
    restricted = replace(
        reference,
        intervals=(
            replace(reference.intervals[0], reason_codes=("cn_price_limit_up_at_open",)),
            *reference.intervals[1:],
        ),
    )
    index = replace(
        index, market_adapter=cn_domestic_equity_etf_v1(), unified_status={str(A): restricted}
    )
    assert not can_enter(index, str(A), D[2])
    assert can_exit(index, str(A), D[2])
    terminal = SimpleNamespace(last_trading_session=D[1], settlement_session=D[4])
    index = replace(index, lifecycle_by_security={str(A): (terminal,)})
    assert not is_tradable(index, str(A), D[2])
    assert not can_exit(index, str(A), D[2])
    assert has_frozen_evidence(index, str(A), D[2])
    assert not has_frozen_evidence(index, str(A), D[5])


def test_unknown_status_marks_quotes_blocks_exit_then_retries_when_status_returns():
    from dataclasses import replace

    import pytest

    from style_rotation.experiment.backtest_runtime import (
        _benchmark_panel,
        _market_panel,
        _simulate,
    )
    from style_rotation.strategy.runtime import StrategyTargetDecision, StrategyTargetPosition

    for missing_quote in (False, True):
        ctx = context()
        item = ctx.unified_investment.asset_inputs[0]
        status = replace(
            item.reference.status,
            intervals=(
                *item.reference.status.intervals,
                AssetStatusInterval(
                    D[7], D[7] + timedelta(days=1), True, True, True, False, None, ()
                ),
            ),
        )
        quote_days = tuple(d for d in D if not (missing_quote and d == D[6]))
        item = replace(
            item,
            reference=replace(item.reference, status=status),
            availability=replace(
                item.availability, tradable_sessions=(*item.availability.tradable_sessions, D[7])
            ),
            unknown_trading_sessions=(D[6],),
            valid_price_sessions=quote_days,
        )
        ctx.unified_investment = replace(ctx.unified_investment, asset_inputs=(item,))
        buy = StrategyTargetDecision(
            D[1], D[2], 1, 1, 1.0, 1, (), (StrategyTargetPosition(A, 1.0, 1, 1.0, 1.0, False),), 0.0
        )
        sell = StrategyTargetDecision(D[5], D[6], 0, 0, 1.0, 1, (), (), 1.0)
        frame = pd.DataFrame(
            dict(
                security_sid=[str(A)] * len(D),
                session_date=D,
                open_adj=[1.0] * 6 + [2.0, 3.0],
                close_adj=[1.0] * 6 + [2.0, 3.0],
            )
        )
        market = frame.loc[frame.session_date.isin(quote_days)]
        path, trades, holdings = _simulate(
            context=ctx,
            strategy=SimpleNamespace(decisions=(buy, sell), target_dataset_id=UUID(int=91)),
            sessions=D,
            market=_market_panel(market),
            benchmark=_benchmark_panel(frame),
            cost_bps=0,
            experiment_run_id=UUID(int=92),
            defense=None,
            reserve_rates=None,
            settlement_currency="USD",
        )
        assert trades.execution_session.tolist() == [D[2], D[7]]
        assert trades.side.tolist() == ["buy", "sell"]
        assert path.iloc[6].gross_nav == pytest.approx(1.0 if missing_quote else 2.0)
        assert path.iloc[7].gross_nav == pytest.approx(3.0)
        assert path.iloc[6].unknown_status_held_sids == str(A)
        assert (
            "unverified_trading_status_orders_blocked" in path.iloc[6].execution_constraint_reason
        )
        assert "pending_sell_order" in path.iloc[6].execution_constraint_reason
        assert not has_frozen_evidence(build_execution_constraint_index(ctx), str(A), D[6])
        assert holdings.loc[holdings.session_date == D[6], "close_weight"].iloc[0] == 1.0


def test_missing_status_policy_never_overrides_terminal_settlement_evidence():
    from dataclasses import replace

    from style_rotation.experiment.execution_constraints import (
        can_value_holding,
        has_trade_restriction_evidence,
        has_unknown_status_evidence,
    )

    index = build_execution_constraint_index(context())
    assert has_unknown_status_evidence(index, str(A), D[7])
    terminal = SimpleNamespace(last_trading_session=D[5], settlement_session=D[6])
    index = replace(index, lifecycle_by_security={str(A): (terminal,)})
    assert not has_unknown_status_evidence(index, str(A), D[7])
    assert not has_trade_restriction_evidence(index, str(A), D[7])
    assert not can_value_holding(index, str(A), D[7])
