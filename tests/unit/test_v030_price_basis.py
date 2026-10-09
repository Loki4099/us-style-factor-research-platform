from datetime import date

import pandas as pd
import pytest

from style_rotation.data.ingestion.listing_bridge import repair_truncated_split_coordinate
from style_rotation.data.ingestion.price_basis import restore_as_traded_close


def test_future_window_event_changes_earlier_raw_prices_but_not_same_day():
    bars = pd.DataFrame(
        dict(
            listing_sid=["s"] * 3,
            session_date=pd.to_datetime(["2026-06-29", "2026-06-30", "2026-07-01"]),
            close_provider_split_normalized=[100.0, 110.0, 120.0],
        )
    )
    actions = pd.DataFrame(
        dict(
            listing_sid=["s", "s"],
            effective_date=pd.to_datetime(["2026-07-01", "2026-08-01"]),
            split_ratio=[1.057, 2.0],
        )
    )
    before = bars.copy(deep=True)
    raw = restore_as_traded_close(bars, actions, coordinate_through=date(2026, 7, 1))
    assert raw.tolist() == pytest.approx([105.7, 116.27, 120.0])
    full = restore_as_traded_close(bars, actions, coordinate_through=date(2026, 8, 1))
    assert full.tolist() == pytest.approx([211.4, 232.54, 240.0])
    pd.testing.assert_frame_equal(bars, before)
    truncated = restore_as_traded_close(bars.iloc[:2], actions, coordinate_through=date(2026, 7, 1))
    assert truncated.tolist() == pytest.approx(raw.iloc[:2].tolist())


@pytest.mark.parametrize("ratio", [-1, float("nan"), float("inf")])
def test_invalid_action_cannot_be_used_to_reconstruct_prices(ratio):
    bars = pd.DataFrame(
        dict(
            listing_sid=["s"], session_date=["2026-06-30"], close_provider_split_normalized=[100.0]
        )
    )
    actions = pd.DataFrame(
        dict(listing_sid=["s"], effective_date=["2026-07-01"], split_ratio=[ratio])
    )
    with pytest.raises(ValueError, match="invalid_split_ratio"):
        restore_as_traded_close(bars, actions, coordinate_through=date(2026, 7, 1))


def test_candidate_basis_repair_needs_action_evidence_and_matching_coordinate():
    old = pd.DataFrame(
        dict(
            listing_sid=["old"] * 3,
            session_date=pd.date_range("2026-06-28", periods=3),
            close_provider_split_normalized=[100.0, 110.0, 120.0],
            close_as_traded=[100.0, 110.0, 120.0],
            split_ratio=[0.0, 0.0, 0.0],
        )
    )
    fresh = old.assign(listing_sid="new", close_as_traded=[105.7, 116.27, 126.84])
    fresh = pd.concat(
        [
            fresh,
            pd.DataFrame(
                [
                    dict(
                        listing_sid="new",
                        session_date=pd.Timestamp("2026-07-01"),
                        close_provider_split_normalized=121.0,
                        close_as_traded=121.0,
                        split_ratio=1.057,
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    identities = {"old": "s", "new": "s"}
    fixed, events = repair_truncated_split_coordinate(old, fresh, "new", "old", identities)
    assert fixed.close_as_traded.tolist() == pytest.approx([105.7, 116.27, 126.84])
    assert old.close_as_traded.tolist() == [100.0, 110.0, 120.0]
    assert len(events) == 1
    with pytest.raises(ValueError, match="later_action_evidence"):
        repair_truncated_split_coordinate(old, fresh.iloc[:3], "new", "old", identities)
    with pytest.raises(ValueError, match="as_traded_prices_differ"):
        repair_truncated_split_coordinate(
            old, fresh.assign(split_ratio=0.5), "new", "old", identities
        )


def test_duplicate_event_is_rejected_instead_of_double_applying_split():
    bars = pd.DataFrame(
        dict(
            listing_sid=["s"], session_date=["2026-06-30"], close_provider_split_normalized=[100.0]
        )
    )
    actions = pd.DataFrame(
        dict(listing_sid=["s", "s"], effective_date=["2026-07-01"] * 2, split_ratio=[2.0, 2.0])
    )
    with pytest.raises(ValueError, match="duplicate_split_event"):
        restore_as_traded_close(bars, actions, coordinate_through=date(2026, 7, 1))
