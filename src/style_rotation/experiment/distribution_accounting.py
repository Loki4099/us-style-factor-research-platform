"""Share entitlements in an otherwise notional daily portfolio.

All values are fractions of the preceding portfolio value. At ex-date open we
use physical mother/child opens, never the child close used by factor returns.
Pending lots are kept distinct so old shares of the same child remain sellable.
"""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class DistributionLot:
    event: object
    value: float


def events_for(context):
    events = {}
    for ref in getattr(context, "unified_valuation", ()):
        for event in getattr(ref, "distributions", ()):
            previous = events.setdefault(event.event_key, event)
            if previous != event:
                raise ValueError("conflicting_distribution_revisions_in_run")
    return tuple(sorted(events.values(), key=lambda e: (e.effective_session, e.event_key)))


def open_entitlements(*, events, session, previous_session, close_weights,
                      open_notionals, pending, price, prior_price):
    """Credit rights only to cum-distribution holdings; preserve real overnight P&L."""
    lots = []
    for lot in pending:
        sid = str(lot.event.child_security_sid)
        amount = lot.value * price(sid, session, "open_adj") / prior_price(
            sid, previous_session, "close_adj")
        lots.append(DistributionLot(lot.event, amount))
    for event in events:
        if event.effective_session != session or previous_session is None:
            continue
        parent, child = str(event.parent_security_sid), str(event.child_security_sid)
        held = close_weights.get(parent, 0.0)
        if held <= 0:
            continue
        shares = held / prior_price(parent, previous_session, "close_as_traded")
        # Replace, rather than augment, the parent's reinvested TR calculation.
        open_notionals[parent] = shares * price(parent, session, "open_as_traded")
        received = shares * float(event.shares_per_parent) * price(child, session, "open_as_traded")
        if not math.isfinite(received) or received <= 0:
            raise ValueError("distribution_entitlement_value_invalid")
        open_notionals[child] = open_notionals.get(child, 0.0) + received
        lots.append(DistributionLot(event, received))
    return tuple(lots)


def execution_target(*, session, lots, overnight_factor, pretrade_weights, target,
                     last_targets, can_sell):
    """Reconcile one order per child; no duplicate liquidation plus strategy trade."""
    reasons = []
    grouped = {}
    for lot in lots:
        sid = str(lot.event.child_security_sid)
        grouped.setdefault(sid, []).append(lot)
    result = None if target is None else dict(target)
    remaining = []
    for sid, items in grouped.items():
        protected, releasable = [], []
        for lot in items:
            if session < lot.event.executable_from or not can_sell(sid, session):
                protected.append(lot)
            else:
                releasable.append(lot)
        floor = sum(l.value for l in protected) / overnight_factor
        current = pretrade_weights.get(sid, 0.0)
        if floor > current + 1e-10:
            raise ValueError("distribution_pending_lot_exceeds_holding")
        remaining.extend(protected)
        if protected:
            reasons.append("pending_distribution_receipt_or_tradability")
        if target is not None:
            # A simultaneous strategy order already accounts for delivered shares.
            result[sid] = max(result.get(sid, 0.0), floor)
        elif releasable:
            if result is None:
                result = dict(pretrade_weights)
            entitled = sum(l.value for l in releasable) / overnight_factor
            wanted = last_targets.get(sid, 0.0)
            # Sell only the new entitlement's surplus. Existing freely held shares
            # are not silently liquidated by a corporate action.
            sale = min(entitled, max(0.0, current - wanted))
            result[sid] = max(floor, current - sale)
        if releasable:
            reasons.append("distribution_entitlement_reconciled")
    if result is not None:
        excess = sum(result.values()) - 1.0
        if excess > 1e-12:
            increases = {sid: max(0.0, value - pretrade_weights.get(sid, 0.0))
                         for sid, value in result.items()}
            available = sum(increases.values())
            if excess > available + 1e-10:
                raise ValueError("distribution_protected_holdings_exceed_budget")
            for sid, increase in increases.items():
                result[sid] -= increase * min(1.0, excess / available)
            reasons.append("pending_distribution_protected_budget")
        result = {sid: weight for sid, weight in result.items() if weight > 1e-15}
    return result, tuple(remaining), tuple(reasons)


def close_entitlements(lots, *, session, overnight_factor, intraday_factor, price):
    return tuple(DistributionLot(lot.event, lot.value / overnight_factor / intraday_factor * (
        price(str(lot.event.child_security_sid), session, "close_adj") /
        price(str(lot.event.child_security_sid), session, "open_adj"))) for lot in lots)
