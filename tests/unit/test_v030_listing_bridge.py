import pandas as pd
import pytest

from style_rotation.data.ingestion.listing_bridge import bridge_listing


def frames():
    old = pd.DataFrame(
        dict(
            listing_sid=["old"] * 3,
            session_date=pd.date_range("2026-06-24", periods=3),
            close_as_traded=[10.0, 11.0, 12.0],
            close_provider_split_normalized=[5.0, 5.5, 6.0],
        )
    )
    fresh = old.assign(listing_sid="new", close_provider_split_normalized=[10.0, 11.0, 12.0])
    return old, fresh


def test_verified_alias_preserves_prices_and_changes_only_listing_coordinate():
    old, fresh = frames()
    result = bridge_listing(old, fresh, "new", "old", {"new": "security", "old": "security"})
    assert set(result.listing_sid) == {"old"}
    assert result.close_provider_split_normalized.tolist() == [10.0, 11.0, 12.0]
    assert set(fresh.listing_sid) == {"new"}


@pytest.mark.parametrize(
    "defect,reason",
    [
        ("identity", "identity_differs"),
        ("overlap", "insufficient_overlap"),
        ("price", "as_traded_prices_differ"),
        ("coordinate", "not_constant"),
        ("null", "invalid_price"),
    ],
)
def test_bad_alias_cannot_be_silently_spliced(defect, reason):
    old, fresh = frames()
    identities = {"old": "security", "new": "security"}
    if defect == "identity":
        identities["new"] = "different"
    if defect == "overlap":
        fresh = fresh.iloc[:2]
    if defect == "price":
        fresh.loc[0, "close_as_traded"] = 20
    if defect == "coordinate":
        fresh.loc[0, "close_provider_split_normalized"] = 20
    if defect == "null":
        fresh.loc[0, "close_as_traded"] = float("nan")
    with pytest.raises(ValueError, match=reason):
        bridge_listing(old, fresh, "new", "old", identities)
