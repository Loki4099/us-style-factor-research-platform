from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID
import numpy as np
import pandas as pd
import pytest

from style_rotation.data.security_distribution import SecurityDistribution, apply_distribution_facts
from style_rotation.data.total_return import calculate_total_return_ohlc
from style_rotation.experiment.distribution_accounting import DistributionLot, execution_target
from style_rotation.experiment.backtest_runtime import _market_panel, _benchmark_panel, _simulate

P, C = UUID(int=201), UUID(int=202)
DAYS = tuple(date(2026, 9, 29)+timedelta(days=i) for i in range(5))


def event(**changes):
    value = SecurityDistribution(UUID(int=101), "issuer-event", P, C, DAYS[2], DAYS[2], DAYS[2],
        Decimal("1"), "USD", datetime(2026,9,20,tzinfo=UTC), UUID(int=301), "a"*64,
        Decimal("70"), Decimal("70"), UUID(int=401), "b"*64,
        datetime(2026,10,2,tzinfo=UTC), Decimal("6.665"))
    return replace(value, **changes)


def mother_frame():
    close = [100.,100.,30.,33.,33.]
    return pd.DataFrame(dict(listing_sid=[str(P)]*5, security_sid=[str(P)]*5,
        session_date=pd.to_datetime(DAYS), currency=["USD"]*5,
        open_provider_split_normalized=close, high_provider_split_normalized=close,
        low_provider_split_normalized=close, close_provider_split_normalized=close,
        close_as_traded=close, volume_provider_split_normalized=[100.]*5,
        cash_dividend=[0.]*5, capital_gain_distribution=[0.]*5, split_ratio=[0.]*5))


def simulate(*, child_close=70., delay=0, cost=0., extra_decision=None, event_value=None):
    e = event_value or event(receipt_session=DAYS[2]+timedelta(days=delay),
                            executable_from=DAYS[2]+timedelta(days=delay),
                            child_close=Decimal(str(child_close)))
    mother = apply_distribution_facts(mother_frame(), (e,))
    child = pd.DataFrame(dict(security_sid=[str(C)]*3, session_date=pd.to_datetime(DAYS[2:]),
        open_adj=[70.,child_close,child_close], close_adj=[child_close]*3,
        close_as_traded=[child_close]*3))
    context = SimpleNamespace(security_asset_states=(), lifecycle_events=(),
        unified_valuation=(SimpleNamespace(distributions=(e,)),))
    decision = SimpleNamespace(decision_session=DAYS[0], execution_session=DAYS[1],
        target=SimpleNamespace(asset_weights=((str(P),Decimal(1)),),cash_weight=Decimal(0)))
    plan=SimpleNamespace(target_id=UUID(int=999),decisions=(decision,)+(tuple([extra_decision]) if extra_decision else ()))
    benchmark=pd.DataFrame(dict(security_sid=["benchmark"]*5,session_date=pd.to_datetime(DAYS),
        open_adj=[1.]*5,close_adj=[1.]*5))
    return _simulate(context=context,strategy=None,sessions=DAYS,
        market=_market_panel(pd.concat([mother,child],ignore_index=True)),
        benchmark=_benchmark_panel(benchmark),cost_bps=cost,experiment_run_id=UUID(int=998),
        defense=None,reserve_rates=None,settlement_currency="USD",target_plan=plan)


def test_independent_100_to_30_plus_70_then_mother_33_cash_70():
    frame = apply_distribution_facts(mother_frame(), (event(),))
    np.testing.assert_allclose(frame.close_adj,[1.,1.,1.,1.1,1.1])
    path,trades,holdings=simulate()
    np.testing.assert_allclose(path.gross_nav,[1.,1.,1.,1.03,1.03])
    sells=trades[trades.side.eq("sell")]
    assert len(sells)==1 and sells.iloc[0].security_sid==str(C)
    assert path.iloc[-1].reserve_weight==pytest.approx(70/103)
    assert str(P) in set(holdings.security_sid)


def test_child_close_cannot_change_same_open_sale_or_parent_open_value():
    a, ta, _=simulate(child_close=70.)
    b, tb, _=simulate(child_close=140.)
    np.testing.assert_allclose(a.gross_nav,b.gross_nav)
    pd.testing.assert_frame_equal(ta,tb)


def test_cost_is_charged_on_child_sale():
    path,trades,_=simulate(cost=10.)
    assert path.iloc[2].transaction_cost_fraction==pytest.approx(.7*.001)
    assert path.iloc[-1].net_nav==pytest.approx(1.03*(1-.001)*(1-.0007))


def test_delay_keeps_child_entitlement_until_receipt():
    path,trades,holdings=simulate(delay=1)
    assert str(C) in set(holdings.loc[holdings.session_date.eq(DAYS[2]),'security_sid'])
    assert trades.loc[trades.side.eq("sell"),"execution_session"].tolist()==[DAYS[3]]
    assert path.iloc[-1].gross_nav==pytest.approx(1.03)


def test_simultaneous_selected_child_is_one_net_order():
    decision=SimpleNamespace(decision_session=DAYS[1],execution_session=DAYS[2],
        target=SimpleNamespace(asset_weights=((str(P),Decimal('.3')),(str(C),Decimal('.7'))),cash_weight=Decimal(0)))
    path,trades,holdings=simulate(extra_decision=decision)
    assert trades.loc[trades.execution_session.eq(DAYS[2])].empty
    assert str(C) in set(holdings.loc[holdings.session_date.eq(DAYS[2]),'security_sid'])


def test_pending_entitlement_does_not_freeze_preexisting_child_shares():
    e=event(receipt_session=DAYS[3],executable_from=DAYS[3])
    target,lots,reasons=execution_target(session=DAYS[2],lots=(DistributionLot(e,.2),),
        overnight_factor=1.,pretrade_weights={str(C):.5},target={},last_targets={},can_sell=lambda *_:True)
    assert target=={str(C):.2} and lots
    assert reasons


def test_two_child_distributions_are_both_liquidated():
    other=event(child_security_sid=UUID(int=203),event_key="second")
    result,left,_=execution_target(session=DAYS[2],lots=(DistributionLot(event(),.3),DistributionLot(other,.4)),
        overnight_factor=1.,pretrade_weights={str(C):.3,str(other.child_security_sid):.4},
        target=None,last_targets={},can_sell=lambda *_:True)
    assert result=={} and not left


def test_untradeable_received_child_stays_pending():
    result,left,reasons=execution_target(session=DAYS[2],lots=(DistributionLot(event(),.7),),
        overnight_factor=1.,pretrade_weights={str(C):.7},target=None,last_targets={},can_sell=lambda *_:False)
    assert result is None and left and reasons


def test_provider_pseudo_split_is_reversed_and_not_used_as_share_ratio():
    original=mother_frame()
    raw=original.copy()
    for field in ('open','high','low','close'):
        raw.loc[:1,field+'_provider_split_normalized']/=6.665
    raw.loc[:1,'volume_provider_split_normalized']*=6.665
    raw.loc[2,'split_ratio']=6.665
    result=apply_distribution_facts(raw,(event(),))
    np.testing.assert_allclose(result.close_provider_split_normalized,original.close_as_traded)
    np.testing.assert_allclose(result.total_return_index,[1,1,1,1.1,1.1])
    assert result.loc[2,'split_ratio']==0
    pd.testing.assert_frame_equal(result,apply_distribution_facts(result,(event(),)))


def test_unreviewed_provider_ratio_is_not_silently_overridden():
    raw=mother_frame();raw.loc[2,'split_ratio']=2.
    with pytest.raises(ValueError,match="unreviewed_provider_split"):
        apply_distribution_facts(raw,(event(),))


def test_real_two_percent_loss_is_preserved():
    raw=mother_frame();raw.loc[2,['open_provider_split_normalized','high_provider_split_normalized',
        'low_provider_split_normalized','close_provider_split_normalized','close_as_traded']]=28.
    result=apply_distribution_facts(raw,(event(),))
    assert result.loc[2,'close_adj']==pytest.approx(.98)


def test_invalid_noncash_value_fails_closed():
    with pytest.raises(ValueError,match="nonnegative"):
        calculate_total_return_ohlc(open_price=[100,30],high_price=[100,30],low_price=[100,30],
            close_price=[100,30],cash_dividend=[0,0],capital_gain_distribution=[0,0],security_distribution_value=[0,-70])


def test_increment_only_rebuilds_affected_price_tail(monkeypatch):
    import style_rotation.data.refresh.cleaning as cleaning
    base=mother_frame().iloc[:2].copy()
    # Use a normal no-event third day to check continuation independently.
    new=mother_frame().iloc[:3].copy()
    new.loc[2,['open_provider_split_normalized','high_provider_split_normalized',
        'low_provider_split_normalized','close_provider_split_normalized','close_as_traded']]=105.
    key=['listing_sid','session_date']
    parent=cleaning.build_total_return_panel(base.set_index(key))
    update=cleaning.build_total_return_panel(new.iloc[1:].set_index(key))
    original=cleaning.build_total_return_panel
    calls=[]
    def tracked(frame):
        calls.append(len(frame))
        return original(frame)
    monkeypatch.setattr(cleaning,'build_total_return_panel',tracked)
    merged=cleaning.merge_canonical_increment(parent,(update,))
    np.testing.assert_allclose(merged.close_adj,[1.,1.,1.05])
    assert calls==[2]
    calls.clear()
    volume=parent.copy();volume.iloc[-1,volume.columns.get_loc('volume_provider_split_normalized')]=123.
    changed=cleaning.merge_canonical_increment(parent,(volume,))
    assert calls==[]
    assert changed.iloc[-1].volume_provider_split_normalized==123.
    np.testing.assert_array_equal(changed.close_adj,parent.close_adj)


def test_price_revision_is_not_treated_as_volume_or_representation_noise():
    from style_rotation.data.refresh.cleaning import build_total_return_panel, merge_canonical_increment
    raw=mother_frame().iloc[:2].copy()
    parent=build_total_return_panel(raw.set_index(['listing_sid','session_date']))
    raw.loc[1,['open_provider_split_normalized','high_provider_split_normalized',
        'low_provider_split_normalized','close_provider_split_normalized','close_as_traded']]=99.
    update=build_total_return_panel(raw.set_index(['listing_sid','session_date']))
    result=merge_canonical_increment(parent,(update,))
    assert result.iloc[-1].close_adj==pytest.approx(.99)
    assert result.attrs['incremental_maintenance']['rebuilt_listing_count']==1


def test_event_document_round_trips_without_losing_decimal_or_time_identity():
    import json
    from dataclasses import asdict
    from style_rotation.data.security_distribution import decode
    value=event()
    restored=decode(json.loads(json.dumps(asdict(value),default=str)))
    assert value==restored and value.fingerprint==restored.fingerprint


def test_changed_distribution_valuation_creates_new_fact_identity():
    first=event()
    second=replace(first,revision_id=UUID(int=9991),child_close=Decimal('69'))
    assert second.fingerprint != first.fingerprint
    corrected=apply_distribution_facts(apply_distribution_facts(mother_frame(),(first,)),(second,))
    assert corrected.loc[2,'close_adj']==pytest.approx(.99)


def test_delayed_receipt_retries_original_target_instead_of_leaving_sale_proceeds_idle():
    decision=SimpleNamespace(decision_session=DAYS[1],execution_session=DAYS[2],
        target=SimpleNamespace(asset_weights=((str(P),Decimal('1')),),cash_weight=Decimal(0)))
    path,trades,holdings=simulate(delay=1,extra_decision=decision)
    assert path.iloc[2].reserve_weight == pytest.approx(0.)
    assert path.iloc[3].reserve_weight == pytest.approx(0.)
    day_trades=trades.loc[trades.execution_session.eq(DAYS[3])]
    assert set(zip(day_trades.security_sid,day_trades.side))=={(str(P),'buy'),(str(C),'sell')}


def test_full_yahoo_cleaner_carries_reviewed_event_separately_from_cash_fields():
    import json
    from style_rotation.data.refresh.cleaning import clean_yahoo_chart_payload
    timestamps=[int(datetime.combine(d,datetime.min.time(),tzinfo=UTC).timestamp())+16*3600 for d in DAYS]
    values=[100/6.665,100/6.665,30.,33.,33.]
    payload=json.dumps(dict(chart=dict(error=None,result=[dict(meta=dict(symbol="MOTHER",currency="USD"),
        timestamp=timestamps,indicators=dict(quote=[dict(open=values,high=values,low=values,close=values,
        volume=[667]*5)],adjclose=[dict(adjclose=values)]),events=dict(splits={str(timestamps[2]):dict(
        date=timestamps[2],numerator=6665,denominator=1000,splitRatio="6665:1000")}))]))).encode()
    result=clean_yahoo_chart_payload(payload,symbol="MOTHER",listing_sid=str(P),security_sid=str(P),
        as_of_at=datetime(2026,10,4,tzinfo=UTC),distributions=(event(),))
    np.testing.assert_allclose(result.close_adj,[1,1,1,1.1,1.1])
    assert result.iloc[2].security_distribution_value==70
    assert result.iloc[2].split_ratio==0
    plain=clean_yahoo_chart_payload(payload,symbol="MOTHER",listing_sid=str(P),security_sid=str(P),
        as_of_at=datetime(2026,10,4,tzinfo=UTC))
    assert "security_distribution_value" not in plain
