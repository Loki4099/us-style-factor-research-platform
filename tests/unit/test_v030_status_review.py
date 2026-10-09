import pytest

from style_rotation.data.status_review import status_gap_reason


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, "status_and_price_evidence_missing"),
        ({"has_direct_price_head": True}, "price_without_independent_trading_evidence"),
        (
            {"has_direct_price_head": True, "has_lifecycle_evidence": True},
            "lifecycle_does_not_establish_full_trading_history",
        ),
        ({"legacy_state_rows": 2}, "legacy_state_gate_and_conflict_review_required"),
        ({"has_listing": False, "legacy_state_rows": 2}, "listing_identity_review_required"),
    ],
)
def test_price_lifecycle_or_legacy_rows_are_review_evidence_not_trading_permission(
    changes, expected
):
    row = dict(
        has_listing=True,
        has_direct_price_head=False,
        legacy_state_rows=0,
        has_lifecycle_evidence=False,
        **{},
    )
    row.update(changes)
    assert status_gap_reason(row) == expected
