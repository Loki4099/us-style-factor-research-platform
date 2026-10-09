from datetime import date

import pytest

from style_rotation.data.ingestion.historical_continuation import consecutive_unchanged


def test_consecutive_trading_day_continuation_includes_weekend():
    assert consecutive_unchanged(date(2026, 9, 25), date(2026, 9, 28), {"a"}, {"a"}) == [
        date(2026, 9, 28)
    ]


def test_changed_members_or_skipped_sessions_cannot_invent_history():
    with pytest.raises(ValueError, match="member_change"):
        consecutive_unchanged(date(2026, 9, 28), date(2026, 9, 29), {"a"}, {"b"})
    with pytest.raises(ValueError, match="consecutive_session"):
        consecutive_unchanged(date(2026, 9, 25), date(2026, 9, 29), {"a"}, {"a"})


@pytest.mark.parametrize("observed", [True, False])
def test_lagged_research_replays_only_existing_daily_production(observed, monkeypatch):
    monkeypatch.setattr(
        "style_rotation.data.ingestion.historical_continuation.reviewed_membership",
        lambda *args: None,
    )
    from contextlib import nullcontext
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.data.ingestion.historical_continuation import next_observed_production

    connection = Mock()
    connection.scalar.return_value = "observed-revision" if observed else None
    engine = Mock()
    engine.connect.return_value = nullcontext(connection)
    pools = Mock()
    old = SimpleNamespace(coverage_end=date(2026, 9, 25))
    latest = SimpleNamespace(coverage_end=date(2026, 9, 29), knowledge_cutoff_at=datetime.now(UTC))
    lane = SimpleNamespace(activation_channel="production")
    if observed:
        assert (
            next_observed_production(engine, pools, lane, old, latest) is pools.resolve.return_value
        )
        assert pools.resolve.call_args.kwargs["asset_pool_revision_id"] == "observed-revision"
    else:
        with pytest.raises(ValueError, match="missing_daily_observation"):
            next_observed_production(engine, pools, lane, old, latest)
        pools.resolve.assert_not_called()
    assert connection.scalar.call_args.args[1]["day"] == date(2026, 9, 28)


def reviewed_fixture(intervals, *, quarantined=False):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import UUID

    from style_rotation.data.baseline import ResearchAssetStateRow
    from style_rotation.data.membership_history import MemberInterval, MembershipReference

    sid, listing = UUID(int=1), UUID(int=2)
    old = SimpleNamespace(
        coverage_start=date(2026, 1, 1),
        coverage_end=date(2026, 9, 25),
        asset_states=(
            ResearchAssetStateRow(
                sid,
                listing,
                date(2026, 1, 1),
                date(2026, 9, 26),
                ("quarantine",) if quarantined else (),
                True,
                not quarantined,
                not quarantined,
            ),
        ),
    )
    new = SimpleNamespace(coverage_end=date(2026, 9, 30))
    reference = MembershipReference(
        UUID(int=3),
        UUID(int=4),
        "reviewed",
        old.coverage_start,
        new.coverage_end,
        datetime.now(UTC),
        tuple(MemberInterval(sid, a, b) for a, b in intervals),
    )
    return old, new, reference


def test_reviewed_gap_replays_exit_and_reentry_even_with_equal_endpoints():
    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation

    old, new, ref = reviewed_fixture(
        [(date(2026, 1, 1), date(2026, 9, 28)), (date(2026, 9, 30), None)]
    )
    result = prepare_reviewed_continuation(old, new, ref)
    assert result["sessions"] == [date(2026, 9, 28), date(2026, 9, 29), date(2026, 9, 30)]
    assert result["states"][0] == old.asset_states[0]
    tails = result["states"][1:]
    assert [(s.effective_from, s.is_member) for s in tails] == [
        (date(2026, 9, 26), True),
        (date(2026, 9, 28), False),
        (date(2026, 9, 30), True),
    ]
    assert all(s.is_tradable for s in tails)  # exit is not delisting
    assert result["membership"].membership_revision_id == ref.membership_revision_id


def test_reviewed_reentry_cannot_restore_quarantined_asset():
    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation

    old, new, ref = reviewed_fixture(
        [(date(2026, 1, 1), date(2026, 9, 28)), (date(2026, 9, 30), None)], quarantined=True
    )
    with pytest.raises(ValueError, match="readmission_requires_status_review"):
        prepare_reviewed_continuation(old, new, ref)


def test_reviewed_new_security_still_requires_independent_admission():
    from dataclasses import replace
    from uuid import UUID

    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation
    from style_rotation.data.membership_history import MemberInterval

    old, new, ref = reviewed_fixture([(date(2026, 1, 1), None)])
    ref = replace(ref, intervals=(*ref.intervals, MemberInterval(UUID(int=8), date(2026, 9, 28))))
    result = prepare_reviewed_continuation(old, new, ref)
    assert UUID(int=8) in ref.members(new.coverage_end)
    assert all(s.security_sid != UUID(int=8) for s in result["states"])
    pending = result["disclosure"]["pending_member_admissions"]
    assert pending[0]["security_sid"] == str(UUID(int=8))
    assert pending[0]["excluded_from"] == "2026-09-28"
    assert (
        str(UUID(int=8))
        in result["disclosure"]["membership_rebase"]["members_without_admitted_state"]
    )


def test_reviewed_window_can_bridge_absent_daily_snapshot(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock

    from style_rotation.data.ingestion.historical_continuation import next_observed_production

    old, new, _ = reviewed_fixture([(date(2026, 1, 1), None)])
    new.knowledge_cutoff_at = None
    c = Mock()
    c.scalar.return_value = None
    engine = Mock()
    engine.connect.return_value = nullcontext(c)
    monkeypatch.setattr(
        "style_rotation.data.ingestion.historical_continuation.reviewed_membership",
        lambda *args: object(),
    )
    assert (
        next_observed_production(engine, Mock(), SimpleNamespace(activation_channel="x"), old, new)
        is new
    )


def test_reviewed_member_missing_from_old_states_cannot_be_silently_skipped():
    from dataclasses import replace
    from uuid import UUID

    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation
    from style_rotation.data.membership_history import MemberInterval

    old, new, ref = reviewed_fixture([(date(2026, 1, 1), None)])
    # An earlier acquisition filter dropped a member before the tail starts.
    ref = replace(ref, intervals=(*ref.intervals, MemberInterval(UUID(int=8), date(2026, 8, 1))))
    with pytest.raises(ValueError, match="member_states_require_rebuild"):
        prepare_reviewed_continuation(old, new, ref)


def test_declared_unavailable_member_stays_in_history_without_blocking_every_tail():
    from dataclasses import replace
    from uuid import UUID

    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation
    from style_rotation.data.membership_history import MemberInterval

    old, new, ref = reviewed_fixture([(date(2026, 1, 1), None)])
    missing = UUID(int=8)
    ref = replace(ref, intervals=(*ref.intervals, MemberInterval(missing, date(2026, 8, 1))))
    disclosure = {"membership_rebase": {"members_without_admitted_state": [str(missing)]}}
    result = prepare_reviewed_continuation(old, new, ref, prior_disclosure=disclosure)
    assert missing in ref.members(new.coverage_end)
    assert all(s.security_sid != missing for s in result["states"])
    assert result["disclosure"]["membership_rebase"] == disclosure["membership_rebase"]


def test_new_member_prices_and_current_status_do_not_invent_past_tradability():
    from dataclasses import replace
    from uuid import UUID

    from style_rotation.data.baseline import ResearchAssetStateRow
    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation
    from style_rotation.data.membership_history import MemberInterval

    old, new, ref = reviewed_fixture([(date(2026, 1, 1), None)])
    sid = UUID(int=8)
    ref = replace(ref, intervals=(*ref.intervals, MemberInterval(sid, date(2026, 9, 28))))
    new.asset_states = (
        ResearchAssetStateRow(sid, UUID(int=9), date(2026, 9, 30), date(2026, 10, 1)),
    )
    result = prepare_reviewed_continuation(old, new, ref)
    states = [s for s in result["states"] if s.security_sid == sid]
    assert [(s.effective_from, s.is_member, s.is_tradable) for s in states] == [
        (date(2026, 9, 28), True, False),
        (date(2026, 9, 30), True, True),
    ]
    assert (
        result["disclosure"]["new_member_admissions"][0]["trading_status_observed_on"]
        == "2026-09-30"
    )


def test_reviewed_continuation_compares_actual_observation_day_not_price_day(monkeypatch):
    from contextlib import nullcontext
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import UUID

    from style_rotation.data.ingestion.historical_continuation import reviewed_membership
    from style_rotation.data.membership_history import MemberInterval

    old, new, prior = reviewed_fixture([(date(2026, 1, 1), None)])
    ref = replace(
        prior,
        membership_revision_id=UUID(int=90),
        intervals=(*prior.intervals, MemberInterval(UUID(int=8), new.coverage_end)),
    )
    old.universe_definition_id = ref.universe_id
    old.membership_revision_id = prior.membership_revision_id
    new.membership_revision_id = UUID(int=91)
    connection = Mock()
    connection.scalar.side_effect = [ref.membership_revision_id, old.coverage_end]
    connection.execute.return_value.scalars.return_value = [UUID(int=1)]
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    monkeypatch.setattr(
        "style_rotation.data.membership_history.pin_membership",
        lambda engine, universe, revision_id: (
            ref if revision_id == ref.membership_revision_id else prior
        ),
    )
    assert reviewed_membership(engine, old, new) == ref
    assert connection.execute.call_args.args[1]["day"] == old.coverage_end
    connection.scalar.side_effect = [ref.membership_revision_id, new.coverage_end, {}]
    with pytest.raises(ValueError, match="review_current_members_differ"):
        reviewed_membership(engine, old, new)


def test_reviewed_listing_transfer_preserves_past_and_continues_latest():
    from dataclasses import replace
    from uuid import UUID

    from style_rotation.data.ingestion.historical_continuation import prepare_reviewed_continuation

    old, new, ref = reviewed_fixture([(date(2026, 1, 1), None)])
    first = old.asset_states[0]
    boundary = date(2026, 9, 10)
    old.asset_states = (
        replace(first, effective_to=boundary),
        replace(first, listing_sid=UUID(int=77), effective_from=boundary),
    )
    transition = dict(
        security_sid=first.security_sid,
        from_listing_sid=first.listing_sid,
        to_listing_sid=UUID(int=77),
        effective_from=boundary,
    )
    with pytest.raises(ValueError, match="listing_ambiguous"):
        prepare_reviewed_continuation(old, new, ref)
    result = prepare_reviewed_continuation(old, new, ref, listing_transitions=[transition])
    assert result["states"][:2] == old.asset_states
    assert all(s.listing_sid == UUID(int=77) for s in result["states"][2:])
    with pytest.raises(ValueError, match="listing_ambiguous"):
        prepare_reviewed_continuation(
            old, new, ref, listing_transitions=[dict(transition, effective_from=date(2026, 9, 9))]
        )
