"""Fixed merger receivables are NAV assets, never spendable cash before receipt."""
from dataclasses import dataclass
from datetime import date
import math

POLICY = "fixed_cash_receivable.v1"


@dataclass(frozen=True)
class CashReceivable:
    event: object
    value: float


def applies(event):
    return isinstance(event.settlement_document, dict) and event.settlement_document.get(
        "cash_accounting_policy") == POLICY


def amount_per_share(event, currency):
    doc = event.settlement_document
    legs = doc.get("settlement_legs")
    if (event.event_type != "cash_merger" or event.last_trading_session is None
            or event.last_trading_session >= event.effective_session
            or not isinstance(legs, list) or len(legs) != 1
            or doc.get("settlement_leg_count") != 1):
        raise ValueError("cash_receivable_terms_invalid")
    leg = legs[0]
    if (leg.get("leg_kind") != "cash" or leg.get("valuation_policy") != "fixed_cash"
            or leg.get("currency") != currency or leg.get("target_security_id") is not None
            or leg.get("quantity_per_source_share") is not None):
        raise ValueError("cash_receivable_leg_invalid")
    value = float(leg["cash_amount_per_source_share"])
    if not math.isfinite(value) or value <= 0:
        raise ValueError("cash_receivable_amount_invalid")
    if event.settlement_session is not None:
        if event.settlement_session < event.effective_session or not doc.get("receipt_evidence"):
            raise ValueError("cash_receivable_receipt_evidence_missing")
    return value


def open_receivables(*, events, pending, session, close_weights, open_notionals,
                     reserve_open, prior_close, currency):
    values = list(pending)
    seen = {str(l.event.lifecycle_event_id) for l in values}
    for event in events:
        if not applies(event) or event.effective_session != session:
            continue
        amount = amount_per_share(event, currency)
        sid = str(event.security_sid)
        held = close_weights.get(sid, 0.0)
        if held <= 0:
            continue
        if str(event.lifecycle_event_id) in seen:
            raise ValueError("cash_receivable_duplicate_recognition")
        received = held / prior_close(sid, event.last_trading_session) * amount
        open_notionals.pop(sid, None)
        values.append(CashReceivable(event, received))
        seen.add(str(event.lifecycle_event_id))
    remaining = []
    for lot in values:
        amount_per_share(lot.event, currency)
        receipt = lot.event.settlement_session
        if receipt is not None and receipt <= session:
            reserve_open += lot.value
        else:
            remaining.append(lot)
    return tuple(remaining), reserve_open


def funded_target(target, pretrade_weights, receivable_weight):
    if target is None or receivable_weight <= 0:
        return target, False
    result = dict(target)
    excess = sum(result.values()) - (1.0 - receivable_weight)
    if excess <= 1e-12:
        return result, False
    increases = {sid:max(0.,w-pretrade_weights.get(sid,0.)) for sid,w in result.items()}
    total = sum(increases.values())
    if excess > total + 1e-10:
        raise ValueError("cash_receivable_funding_invariant")
    for sid, value in increases.items():
        result[sid] -= value * min(1.,excess/total)
    return {sid:w for sid,w in result.items() if w>1e-15}, True
