from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from style_rotation.data.asset_selection import (
    AssetIdentity,
    LegacySelectionMismatch,
    ResolvedAssetSelection,
    resolve_asset_selection,
)
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import MemberInterval, MembershipReference


def test_historical_selection_preserves_exited_and_unlisted_assets_without_state_reads():
    first, second = UUID(int=1), UUID(int=2)
    ref = MembershipReference(
        UUID(int=10),
        UUID(int=11),
        "a" * 64,
        date(2020, 1, 1),
        date(2020, 12, 31),
        datetime(2021, 1, 1, tzinfo=UTC),
        (
            MemberInterval(first, date(2020, 1, 1), date(2020, 7, 1)),
            MemberInterval(second, date(2020, 7, 1)),
        ),
    )
    identities = {
        first: AssetIdentity(first, "old", "Old asset", "stock"),
        second: AssetIdentity(second, "new", "New asset", "stock"),
    }
    # No status or market reader exists on this boundary: neither gates selection.
    assets = SimpleNamespace(
        asset_identities=lambda ids: tuple(identities[s] for s in sorted(ids, key=str))
    )
    scope = InvestmentScope("historical_pool", ref.universe_id)
    selected = resolve_asset_selection(
        assets, scope, start=ref.coverage_start, end=ref.coverage_end, membership_reference=ref
    )
    assert set(selected.timeline.security_sids) == {first, second}
    assert selected.missing_master == ()
    assert selected.missing_listing == (first, second)
    later = resolve_asset_selection(
        assets, scope, start=date(2020, 7, 1), end=ref.coverage_end, membership_reference=ref
    )
    assert later.timeline.security_sids == (second,)
    error = LegacySelectionMismatch(selected, (second,))
    assert error.missing_from_legacy == (first,)
    assert error.selection is selected
    assert "missing_master=0" in str(error)


def test_missing_master_is_preserved_and_distinct_from_missing_listing():
    sid = UUID(int=1)
    assets = SimpleNamespace(asset_identities=lambda ids: (AssetIdentity(sid, None, None, None),))
    result = resolve_asset_selection(
        assets,
        InvestmentScope("manual_members", security_sids=(sid,)),
        start=date(2020, 1, 1),
        end=date(2020, 1, 2),
    )
    assert result.timeline.security_sids == (sid,)
    assert result.missing_master == (sid,)
    assert result.missing_listing == (sid,)
    with pytest.raises(ValueError, match="asset_selection_master_scope_differs"):
        ResolvedAssetSelection(result.timeline, ())
