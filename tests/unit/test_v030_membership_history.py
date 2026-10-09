from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import (
    MemberIdentity,
    MemberInterval,
    MembershipReference,
)

A, B, U = UUID(int=1), UUID(int=2), UUID(int=3)
START, EXIT, REENTRY, END = date(2020, 1, 1), date(2020, 2, 1), date(2020, 3, 1), date(2020, 4, 1)
KNOWN = datetime(2026, 9, 30, tzinfo=UTC)


def reference(intervals, identities=()):
    return MembershipReference(U, UUID(int=4), "a" * 64, START, END, KNOWN, intervals, identities)


def test_historical_exit_reentry_and_manual_selection_use_distinct_rules():
    ref = reference(
        (MemberInterval(A, START, EXIT), MemberInterval(A, REENTRY), MemberInterval(B, EXIT))
    )
    history = InvestmentScope("historical_pool", U).timeline(
        None, start=START, end=END, membership_reference=ref
    )
    assert history.members(START) == (A,)
    assert history.members(EXIT) == (B,)
    assert history.members(REENTRY) == (A, B)
    assert history.security_sids == (A, B)
    manual = InvestmentScope("manual_members", security_sids=(A, B)).timeline(
        None, start=START, end=END
    )
    assert manual.members(START) == manual.members(EXIT) == manual.members(REENTRY) == (A, B)
    assert manual.membership_reference is None
    with pytest.raises(ValueError, match="outside"):
        history.members(date(2020, 4, 2))


def test_identity_change_splits_history_only_on_evidenced_dates():
    alias = MemberIdentity(B, A, EXIT, REENTRY, KNOWN, UUID(int=5), "b" * 64)
    ref = reference((MemberInterval(B, START),), (alias,))
    assert ref.members(START) == (B,)
    assert ref.members(EXIT) == (A,)
    assert ref.members(REENTRY) == (B,)
    assert len(ref.timeline(start=START, end=END)) == 3
    with pytest.raises(ValueError, match="overlapping_canonical"):
        replace(ref, intervals=(*ref.intervals, MemberInterval(A, EXIT, REENTRY))).timeline(
            start=START, end=END
        )
    with pytest.raises(ValueError, match="newer"):
        replace(ref, knowledge_cutoff_at=datetime(2026, 9, 29, tzinfo=UTC)).members(EXIT)


def test_timeline_never_invents_members_after_last_observation():
    ref = reference((MemberInterval(A, START),))
    with pytest.raises(ValueError, match="outside_evidence"):
        ref.timeline(start=START, end=date(2020, 4, 2))
    with pytest.raises(ValueError, match="universe_mismatch"):
        InvestmentScope("historical_pool", B).timeline(
            None, start=START, end=END, membership_reference=ref
        )
    # Manual members do not depend on the last observation of any index.
    assert InvestmentScope("manual_members", security_sids=(A,)).timeline(
        None, start=START, end=date(2026, 9, 30)
    ).members(date(2026, 9, 30)) == (A,)


def test_frozen_membership_survives_a_new_head():
    old = reference((MemberInterval(A, START),))

    class Assets:
        head = old

        def membership_reference(self, universe):
            return self.head

    assets = Assets()
    scope = InvestmentScope("historical_pool", U)
    frozen = scope.timeline(assets, start=START, end=END)
    assets.head = replace(
        old, membership_revision_id=UUID(int=6), intervals=(MemberInterval(B, START),)
    )
    new = scope.timeline(assets, start=START, end=END)
    assert frozen.members(END) == (A,)
    assert new.members(END) == (B,)
    assert frozen.fingerprint != new.fingerprint
    assert scope.timeline(None, start=START, end=END, membership_reference=old) == frozen


def test_ambiguous_aliases_and_cycles_are_rejected():
    alias = MemberIdentity(B, A, START, None, KNOWN, UUID(int=5), "b" * 64)
    ref = reference((MemberInterval(B, START),), (alias,))
    with pytest.raises(ValueError, match="ambiguous"):
        replace(ref, identities=(alias, alias)).members(START)
    reverse = replace(alias, alias_security_sid=A, canonical_security_sid=B)
    with pytest.raises(ValueError, match="cycle"):
        replace(ref, identities=(alias, reverse)).members(START)
