from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from style_rotation.data.baseline import ResearchAssetStateRow
from style_rotation.data.ingestion.membership_head import require_unchanged_observation
from style_rotation.data.ingestion.membership_rebase import rebuild_member_flags
from style_rotation.data.membership_history import (
    MemberIdentity,
    MemberInterval,
    MembershipReference,
)


def reference():
    return MembershipReference(
        UUID(int=8),
        UUID(int=9),
        "head",
        date(2026, 1, 1),
        date(2026, 9, 28),
        datetime(2026, 9, 30, tzinfo=UTC),
        (MemberInterval(UUID(int=1), date(2026, 1, 1)),),
    )


def test_daily_head_uses_canonical_identity_and_refuses_gaps_or_changes():
    ref = reference()
    alias = MemberIdentity(
        UUID(int=2),
        UUID(int=1),
        date(2026, 8, 1),
        None,
        datetime(2026, 9, 1, tzinfo=UTC),
        UUID(int=3),
        "hash",
    )
    ref = replace(ref, identities=(alias,))
    assert require_unchanged_observation(ref, {UUID(int=2)}, date(2026, 9, 29)) == {UUID(int=1)}
    with pytest.raises(ValueError, match="missing_daily_observation"):
        require_unchanged_observation(ref, {UUID(int=2)}, date(2026, 9, 30))
    with pytest.raises(ValueError, match="change_requires_dated_events"):
        require_unchanged_observation(ref, {UUID(int=4)}, date(2026, 9, 29))


def test_rebase_corrects_false_exit_without_reenabling_quarantine_or_dropping_member():
    ref = reference()
    ref = replace(ref, intervals=(*ref.intervals, MemberInterval(UUID(int=2), date(2026, 8, 1))))
    state = ResearchAssetStateRow(
        UUID(int=1),
        UUID(int=4),
        date(2026, 8, 27),
        date(2026, 9, 29),
        ("historical_member_exit_holding_only", "quarantine"),
        False,
        False,
        False,
        "frozen",
    )
    states, report = rebuild_member_flags(
        (state,), ref, start=date(2026, 8, 27), end=date(2026, 9, 28)
    )
    assert states[0].is_member
    assert not states[0].is_tradable and not states[0].has_usable_market_data
    assert states[0].reason_codes == ("quarantine",)
    assert report["members_without_admitted_state"] == [str(UUID(int=2))]
    assert set(ref.members(date(2026, 9, 28))) == {UUID(int=1), UUID(int=2)}


def test_rebase_respects_dated_exit_and_reentry_with_same_endpoint_members():
    ref = reference()
    ref = replace(
        ref,
        intervals=(
            MemberInterval(UUID(int=1), date(2026, 1, 1), date(2026, 8, 27)),
            MemberInterval(UUID(int=1), date(2026, 9, 2)),
        ),
    )
    state = ResearchAssetStateRow(UUID(int=1), UUID(int=4), date(2026, 8, 1), date(2026, 9, 29))
    states, _ = rebuild_member_flags((state,), ref, start=date(2026, 8, 1), end=date(2026, 9, 28))
    assert [(s.effective_from, s.is_member) for s in states] == [
        (date(2026, 8, 1), True),
        (date(2026, 8, 27), False),
        (date(2026, 9, 2), True),
    ]
    assert all(s.is_tradable for s in states)


def test_official_events_replay_intermediate_exit_even_when_endpoint_matches():
    from style_rotation.data.ingestion.membership import MemberChange
    from style_rotation.data.ingestion.membership_events import reconcile_event_tail

    ref = reference()
    sid = UUID(int=1)
    events = tuple(
        (sid, MemberChange(day, action, "ONE", "One", date(2026, 9, 27), "source"))
        for day, action in ((date(2026, 9, 29), "deletion"), (date(2026, 9, 30), "addition"))
    )
    rows = reconcile_event_tail(ref, date(2026, 9, 30), {sid}, events)
    extended = replace(ref, coverage_end=date(2026, 9, 30), intervals=rows)
    assert extended.members(date(2026, 9, 28)) == (sid,)
    assert extended.members(date(2026, 9, 29)) == ()
    assert extended.members(date(2026, 9, 30)) == (sid,)
    assert reconcile_event_tail(ref, date(2026, 9, 30), {sid}, events * 2) == rows


def test_event_tail_rejects_unexplained_changes_and_preserves_old_history():
    from style_rotation.data.ingestion.membership_events import reconcile_event_tail

    ref = reference()
    with pytest.raises(ValueError, match="observation_conflict"):
        reconcile_event_tail(ref, date(2026, 9, 30), {UUID(int=2)}, ())
    rows = reconcile_event_tail(ref, date(2026, 9, 30), {UUID(int=1)}, ())
    assert rows == ref.intervals


def test_stale_observation_is_checked_on_its_date_not_projected_to_target():
    from style_rotation.data.ingestion.membership import MemberChange
    from style_rotation.data.ingestion.membership_events import reconcile_event_tail

    ref = reference()
    incoming = UUID(int=2)
    event = MemberChange(date(2026, 9, 30), "addition", "TWO", "Two", date(2026, 9, 29), "source")
    rows = reconcile_event_tail(
        ref, date(2026, 9, 30), {UUID(int=1)}, ((incoming, event),), observed_at=ref.coverage_end
    )
    result = replace(ref, coverage_end=date(2026, 9, 30), intervals=rows)
    assert set(result.members(date(2026, 9, 30))) == {UUID(int=1), incoming}
    with pytest.raises(ValueError, match="observation_conflict"):
        reconcile_event_tail(ref, date(2026, 9, 30), {UUID(int=1)}, ((incoming, event),))
