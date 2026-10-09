from datetime import date
from uuid import UUID

import pytest

from style_rotation.data.investment_scope import InvestmentScope

A, B = UUID(int=1), UUID(int=2)


def test_manual_is_order_independent_but_never_silently_shrinks():
    scope = InvestmentScope("manual_members", security_sids=(B, A))
    assert scope == InvestmentScope("manual_members", security_sids=(A, B))
    assert scope.fingerprint == InvestmentScope("manual_members", security_sids=(A, B)).fingerprint
    assert scope.members(None, as_of=date(2000, 1, 1)) == (A, B)
    assert scope.members(None, as_of=date(2026, 1, 1)) == (A, B)
    with pytest.raises(ValueError, match="duplicate"):
        InvestmentScope("manual_members", security_sids=(A, A))
    with pytest.raises(ValueError, match="members_only"):
        InvestmentScope("manual_members")


def test_historical_pool_resolves_dated_pinned_members():
    class Assets:
        def membership(self, universe, *, as_of, revision_id):
            assert universe == A and revision_id == B
            return {"security_sids": [str(A if as_of.year < 2020 else B)]}

    scope = InvestmentScope("historical_pool", A)
    assert scope.members(Assets(), as_of=date(2010, 1, 1), membership_revision_id=B) == (A,)
    assert scope.members(Assets(), as_of=date(2026, 1, 1), membership_revision_id=B) == (B,)
    with pytest.raises(ValueError, match="universe_only"):
        InvestmentScope("historical_pool", A, (B,))
