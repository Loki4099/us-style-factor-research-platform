from datetime import date
from uuid import UUID

import pandas as pd
import pytest

from style_rotation.data.baseline import ResearchAssetStateRow
from style_rotation.data.ingestion.historical_states import (
    audit_state_price_coverage,
    extend_historical_states,
)

S, L = UUID(int=1), UUID(int=2)
START, CUT, END = date(2026, 1, 1), date(2026, 6, 30), date(2026, 7, 6)


def build(ranges, admissions=None, prior=None):
    return extend_historical_states(
        (ResearchAssetStateRow(S, L, START, date(2026, 7, 1)),) if prior is None else prior,
        {S: ranges},
        {S: L},
        cutoff=CUT,
        target=END,
        admissions=admissions or {},
    )


def test_exit_retains_sellable_holding_state_and_reentry():
    rows = build([(START, date(2026, 7, 2)), (date(2026, 7, 6), None)])
    assert rows[0].effective_to == date(2026, 7, 1)
    assert [(r.effective_from, r.is_member) for r in rows[1:]] == [
        (date(2026, 7, 1), True),
        (date(2026, 7, 2), False),
        (END, True),
    ]
    assert rows[2].is_tradable and rows[2].has_usable_market_data
    assert "historical_member_exit_holding_only" in rows[2].reason_codes
    assert not rows[3].reason_codes


def test_catalog_membership_does_not_silently_admit_asset():
    assert build([(START, None)], prior=()) == ()
    rows = build([(date(2026, 7, 2), None)], {S: date(2026, 7, 2)}, prior=())
    assert len(rows) == 1 and rows[0].effective_from == date(2026, 7, 2)
    with pytest.raises(ValueError, match="admission_not_reviewed"):
        build([(START, None)], {S: date(2026, 7, 2)}, prior=())


def test_overlap_and_moving_old_boundaries_rejected():
    with pytest.raises(ValueError, match="overlapping_membership"):
        build([(START, None), (date(2026, 7, 2), None)])
    with pytest.raises(ValueError, match="invalid_prior_boundary"):
        build([(START, None)], prior=(ResearchAssetStateRow(S, L, START, END),))


def test_post_exit_missing_price_is_not_ignored():
    rows = build([(START, date(2026, 7, 2))])
    prices = pd.DataFrame([dict(listing_sid=str(L), session_date="2026-07-01", close_as_traded=10)])
    result = audit_state_price_coverage(
        rows, prices, [date(2026, 7, 1), date(2026, 7, 2)], cutoff=CUT
    )
    assert result["missing"] == [
        dict(security_sid=str(S), listing_sid=str(L), session_date="2026-07-02", is_member=False)
    ]


def test_freeze_requires_actual_prior_price_not_future_price():
    from dataclasses import replace

    row = replace(
        build([(START, None)])[1],
        is_tradable=False,
        has_usable_market_data=False,
        reason_codes=("research_data_quarantine",),
        valuation_state="research_quarantine_carry_last_legal_close",
    )
    prices = pd.DataFrame([dict(listing_sid=str(L), session_date="2026-07-02", close_as_traded=10)])
    with pytest.raises(ValueError, match="no_legal_prior_mark"):
        audit_state_price_coverage((row,), prices, [date(2026, 7, 1)], cutoff=CUT)
    prices.loc[0, "session_date"] = "2026-06-30"
    assert not audit_state_price_coverage((row,), prices, [date(2026, 7, 1)], cutoff=CUT)["missing"]


def test_member_exit_cannot_buy_but_can_sell_with_valid_prices():
    from style_rotation.experiment.execution_constraints import (
        ExecutionConstraintIndex,
        can_enter,
        can_exit,
    )

    rows = build([(START, date(2026, 7, 2))])
    states = rows
    index = ExecutionConstraintIndex({str(S): states}, {}, {}, None, None)
    assert can_enter(index, str(S), date(2026, 7, 1))
    assert not can_enter(index, str(S), date(2026, 7, 2))
    assert can_exit(index, str(S), date(2026, 7, 2))
