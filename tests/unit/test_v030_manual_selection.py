from types import SimpleNamespace
from uuid import UUID

import pytest

from style_rotation.data.asset_selection import AssetIdentity, ListingIdentity
from style_rotation.data.manual_selection import (
    currently_selectable,
    require_current_manual_investment,
    selectable_catalog,
)
from tests.unit.test_v030_asset_availability import A, D, interval, status


def test_manual_selection_rejects_expired_or_unknown_status_without_inventing_delisting():
    assets = SimpleNamespace(status_reference=lambda sid: status((interval(stop=D[-1]),)))
    assert currently_selectable(assets, A, D[-2])
    assert not currently_selectable(assets, A, D[-1])
    with pytest.raises(ValueError, match="manual_investment_not_currently_selectable"):
        require_current_manual_investment(assets, (A,), D[-1])
    assets.status_reference = lambda sid: status((interval(quarantined=True),))
    assert not currently_selectable(assets, A, D[-1])


def test_pool_membership_is_not_manual_trading_permission():
    listing = ListingIdentity(UUID(int=11), "US", "XNYS", "USD", "XNYS", D[0], None)
    from dataclasses import replace

    # Old unverified coordinates must not hide the admitted actual venue.
    identity = AssetIdentity(
        A,
        "US_STOCK_ONE",
        "One",
        "stock",
        (replace(listing, listing_sid=UUID(int=12), venue_mic="UNRESOLVED"), listing),
    )
    assets = SimpleNamespace(
        asset_identities=lambda ids: (identity,),
        status_reference=lambda sid: status((interval(stop=D[-1]),)),
    )
    pool = SimpleNamespace(
        membership_mode="fixed_research_selection",
        asset_states=(SimpleNamespace(security_sid=A, is_member=True),),
        coverage_end=D[-1],
        asset_pool_revision_id=UUID(int=21),
        activation_channel="pool",
        release_fingerprint="a" * 64,
    )
    pool.universe_key = "fixture_etf"
    pool.universe_definition_id = UUID(int=22)
    reference = SimpleNamespace(coverage_start=D[0], coverage_end=D[-1],
        timeline=lambda **kw: (SimpleNamespace(security_sid=A),))
    assets.membership_reference = lambda universe: reference
    result = selectable_catalog(assets, pool, as_of=D[-1])
    assert len(result.items) == 1 and not result.items[0].currently_available
    # A currently admitted asset remains selectable even if it left the index.
    assets.status_reference = lambda sid: status()
    pool.asset_states = (SimpleNamespace(security_sid=A, is_member=False),)
    assert selectable_catalog(assets, pool, as_of=D[-1]).items[0].currently_available


def test_manual_submission_rechecks_actual_listing_and_keeps_complete_selection():
    from dataclasses import replace

    listing = ListingIdentity(UUID(int=11), "US", "XNYS", "USD", "XNYS", D[0], None)
    identity = AssetIdentity(A, "US_STOCK_ONE", "One", "stock", (listing,))
    assets = SimpleNamespace(
        asset_identities=lambda ids: (identity,), status_reference=lambda sid: status()
    )
    require_current_manual_investment(assets, (A,), D[-1])
    identity = replace(
        identity, listings=(listing, replace(listing, listing_sid=UUID(int=12), venue_mic="XNAS"))
    )
    with pytest.raises(ValueError, match="manual_investment_current_listing_unavailable"):
        require_current_manual_investment(assets, (A,), D[-1])
    identity = replace(identity, listings=(replace(listing, venue_mic="UNRESOLVED"),))
    with pytest.raises(ValueError, match="manual_investment_current_listing_unavailable"):
        require_current_manual_investment(assets, (A,), D[-1])
