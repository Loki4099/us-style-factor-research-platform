from dataclasses import replace
from datetime import date, timedelta

import pandas as pd
import pytest

from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.status_recovery import (
    RECOVERED,
    mask_recovered_quarantine,
    recovery_proposal,
)
from tests.unit.test_v030_asset_availability import Assets, interval, status

START, STOP = date(2026, 7, 1), date(2026, 7, 9)
DAYS = tuple(
    d.session_date
    for d in XNYSCalendarGenerator().generate(START, STOP - timedelta(days=1)).sessions
)


def inputs():
    ref = status(
        (
            interval(date(2026, 1, 1), START),
            interval(
                START,
                STOP,
                data_admitted=False,
                has_usable_market_data=False,
                is_tradable=False,
                quarantined=True,
                reason_codes=("research_data_quarantine",),
            ),
        )
    )
    price = replace(Assets().ref, as_of=DAYS[-1])
    frame = pd.DataFrame(
        dict(
            security_sid=[str(ref.security_sid)] * len(DAYS),
            session_date=DAYS,
            close_adj=[10.0] * len(DAYS),
            close_as_traded=[100.0] * len(DAYS),
            volume_provider_split_normalized=[1000.0] * len(DAYS),
        )
    )
    return ref, price, frame


def propose(ref, price, frame, days=DAYS):
    return recovery_proposal(
        ref, price, frame, sessions=days, calendar_evidence={"calendar_key": "XNYS"}
    )


def test_full_dated_recovery_keeps_prior_frozen_evidence_and_blocks_future():
    ref, price, frame = inputs()
    recovered, evidence = propose(ref, price, frame)
    assert ref.intervals[-1].quarantined
    assert not recovered.intervals[-1].quarantined
    assert recovered.intervals[-1].is_tradable
    assert RECOVERED in recovered.intervals[-1].reason_codes
    assert evidence["retrospectively_reconstructed"]
    assert propose(ref, price, frame) == (recovered, evidence)
    extended = replace(
        ref,
        intervals=(
            ref.intervals[0],
            replace(ref.intervals[1], effective_to=STOP + timedelta(days=3)),
        ),
    )
    retained = mask_recovered_quarantine(extended, recovered)
    assert retained.intervals[-1].effective_from == STOP
    assert retained.intervals[-1].quarantined
    assert mask_recovered_quarantine(ref, recovered).intervals == (ref.intervals[0],)


@pytest.mark.parametrize(
    "defect", ["missing", "zero_volume", "bad_price", "missing_calendar_day", "delisting_reason"]
)
def test_partial_or_conflicting_evidence_never_unfreezes(defect):
    ref, price, frame = inputs()
    days = DAYS
    if defect == "missing":
        frame = frame.iloc[:-1]
    elif defect == "zero_volume":
        frame.loc[0, "volume_provider_split_normalized"] = 0
    elif defect == "bad_price":
        frame.loc[0, "close_adj"] = float("nan")
    elif defect == "missing_calendar_day":
        days = DAYS[:-1]
    else:
        ref = replace(
            ref,
            intervals=(ref.intervals[0], replace(ref.intervals[-1], reason_codes=("delisted",))),
        )
    with pytest.raises(ValueError, match="asset_recovery_"):
        propose(ref, price, frame, days)


@pytest.mark.parametrize("barrier", ["unknown_gap", "not_tradable", "other_quarantine"])
def test_old_positive_state_cannot_bridge_a_gap_or_restriction(barrier):
    ref, price, frame = inputs()
    split = START - timedelta(days=5)
    previous = replace(ref.intervals[0], effective_to=split)
    between = ()
    if barrier != "unknown_gap":
        between = (
            interval(
                split,
                START,
                is_tradable=False,
                quarantined=barrier == "other_quarantine",
                reason_codes=("suspension",),
            ),
        )
    ref = replace(ref, intervals=(previous, *between, ref.intervals[-1]))
    with pytest.raises(ValueError, match="asset_recovery_"):
        propose(ref, price, frame)


def test_adjacent_administrative_segments_share_the_same_contiguous_baseline():
    ref, price, frame = inputs()
    split = DAYS[1]
    first = replace(ref.intervals[-1], effective_to=split)
    second = replace(
        ref.intervals[-1],
        effective_from=split,
        reason_codes=("research_data_quarantine", "historical_member_exit_holding_only"),
    )
    ref = replace(ref, intervals=(ref.intervals[0], first, second))
    recovered, _ = propose(ref, price, frame)
    assert all(i.is_tradable and not i.quarantined for i in recovered.intervals)
    assert "historical_member_exit_holding_only" in recovered.intervals[-1].reason_codes
