from datetime import date, datetime, UTC, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID
import pandas as pd
import pytest
from style_rotation.experiment.backtest_runtime import _simulate, _market_panel, _benchmark_panel
from style_rotation.experiment.cash_receivable import POLICY, amount_per_share

DAYS=tuple(date(2026,10,5)+timedelta(days=i) for i in range(5))
P,C=UUID(int=901),UUID(int=902)


def cash_event(receipt=None):
    return SimpleNamespace(lifecycle_event_id=UUID(int=903),security_sid=P,event_type="cash_merger",
        effective_session=DAYS[2],last_trading_session=DAYS[1],settlement_session=receipt,
        settlement_document=dict(cash_accounting_policy=POLICY,settlement_leg_count=1,
        receipt_evidence=None if receipt is None else {"verified":"fixture"},
        settlement_legs=[dict(leg_kind="cash",valuation_policy="fixed_cash",currency="USD",
        cash_amount_per_source_share="110",target_security_id=None,quantity_per_source_share=None)]))


def run(receipt=None):
    e=cash_event(receipt)
    context=SimpleNamespace(security_asset_states=(),lifecycle_events=(e,),unified_valuation=())
    market=pd.DataFrame([dict(security_sid=str(sid),session_date=pd.Timestamp(d),
        open_adj=100.,close_adj=100.,close_as_traded=100.)
        for sid in (P,C) for d in DAYS if sid==C or d<=DAYS[1]])
    decisions=tuple(SimpleNamespace(decision_session=DAYS[i-1],execution_session=DAYS[i],
        target=SimpleNamespace(asset_weights=((str(sid),Decimal(1)),),cash_weight=Decimal(0)))
        for i,sid in ((1,P),(2,C)))
    benchmark=pd.DataFrame(dict(security_sid=["benchmark"]*5,session_date=pd.to_datetime(DAYS),open_adj=[1.]*5,close_adj=[1.]*5))
    return _simulate(context=context,strategy=None,sessions=DAYS,market=_market_panel(market),
        benchmark=_benchmark_panel(benchmark),cost_bps=0.,experiment_run_id=UUID(int=904),
        defense=None,reserve_rates=None,settlement_currency="USD",
        target_plan=SimpleNamespace(target_id=UUID(int=905),decisions=decisions))


def test_unknown_receipt_is_nav_but_cannot_fund_buys_or_generate_sale_fees():
    path,trades,holdings=run()
    assert list(path.gross_nav)==pytest.approx([1,1,1.1,1.1,1.1])
    assert path.iloc[-1].cash_receivable_weight==pytest.approx(1)
    assert path.iloc[-1].reserve_weight==0
    assert len(trades)==1
    assert holdings.loc[holdings.session_date.ge(DAYS[2])].empty
    assert path.iloc[2:].transaction_cost_fraction.eq(0).all()


def test_receipt_releases_pending_buy_without_counting_cash_twice():
    path,trades,holdings=run(DAYS[3])
    assert list(path.gross_nav)==pytest.approx([1,1,1.1,1.1,1.1])
    assert path.iloc[2].cash_receivable_weight==pytest.approx(1)
    assert path.iloc[3].cash_receivable_weight==0
    child=trades.loc[trades.security_sid.eq(str(C))]
    assert child.execution_session.tolist()==[DAYS[3]]
    assert path.iloc[3].reserve_weight==pytest.approx(0)


def test_receipt_date_without_evidence_is_rejected():
    e=cash_event(DAYS[3]);e.settlement_document["receipt_evidence"]=None
    with pytest.raises(ValueError,match="receipt_evidence"):
        amount_per_share(e,"USD")


def test_terminal_trim_requires_exact_legal_prefix_and_reviewed_event(monkeypatch):
    import style_rotation.data.reviewed_lifecycle as module
    e=cash_event()
    monkeypatch.setattr(module,"current_events",lambda c:(e,))
    old=pd.DataFrame(dict(session_date=pd.to_datetime(DAYS[:3]),close=[100.,101.,101.]))
    ref=SimpleNamespace(security_sid=P)
    legal=old.iloc[:2].copy()
    assert module.verified_terminal_trim(None,ref,old,legal)
    changed=legal.copy();changed.loc[0,"close"]=99.
    assert not module.verified_terminal_trim(None,ref,old,changed)
    assert not module.verified_terminal_trim(None,ref,old,legal.iloc[:1])
    assert not module.verified_terminal_trim(None,SimpleNamespace(security_sid=C),old,legal)


def test_terminal_state_keeps_membership_and_legal_trading_prefix():
    from dataclasses import make_dataclass
    from style_rotation.data.reviewed_lifecycle import terminal_states,TERMINAL
    State=make_dataclass("State",["security_sid","effective_from","effective_to","has_usable_market_data","is_tradable","valuation_state","reason_codes","is_member"])
    original=State(P,DAYS[0],DAYS[-1]+timedelta(days=1),True,True,"market",(),True)
    before,after=terminal_states((original,),(cash_event(),))
    assert before.effective_to==DAYS[2] and before.is_tradable
    assert after.effective_from==DAYS[2] and not after.is_tradable
    assert after.is_member and not after.has_usable_market_data and TERMINAL in after.reason_codes
