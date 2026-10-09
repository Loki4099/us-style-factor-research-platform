from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from style_rotation.data.current_membership import (
    listing_directory_session,
    require_reviewed_listing_change,
)
from style_rotation.data.ingestion.membership import MemberChange
from style_rotation.data.ingestion.membership_events import reconcile_event_tail
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import MemberInterval, MembershipReference


def reference(end=date(2026, 10, 5)):
    return MembershipReference(
        UUID(int=1),
        UUID(int=2),
        "a" * 64,
        date(2010, 11, 1),
        end,
        datetime(2026, 10, 7, tzinfo=UTC),
        (MemberInterval(UUID(int=3), date(2010, 11, 1)),),
    )


def test_preparation_preserves_price_axis_without_inventing_early_members():
    r = reference()
    scope = InvestmentScope("historical_pool", r.universe_id)
    assets = SimpleNamespace(membership_reference=lambda _: r)
    early = date(2010, 7, 28)
    with pytest.raises(ValueError, match="outside_evidence"):
        scope.timeline(assets, start=early, end=r.coverage_end)
    t = scope.preparation_timeline(assets, start=early, end=r.coverage_end)
    assert t.start == early and t.intervals[0].effective_from == r.coverage_start
    with pytest.raises(ValueError, match="outside_evidence"):
        scope.preparation_timeline(assets, start=early, end=date(2026, 10, 6))
    manual = InvestmentScope("manual_members", security_sids=(UUID(int=3),))
    assert (
        manual.preparation_timeline(assets, start=early, end=r.coverage_end)
        .intervals[0]
        .effective_from
        == early
    )


def test_close_basket_requires_exact_next_session_official_events():
    r = reference()
    day = date(2026, 10, 6)
    events = [
        (
            UUID(int=3),
            MemberChange(day, "deletion", "OLD", "Old Co", date(2026, 10, 1), "official"),
        ),
        (
            UUID(int=4),
            MemberChange(day, "addition", "NEW", "New Co", date(2026, 10, 1), "official"),
        ),
    ]
    align = {}
    rows = reconcile_event_tail(
        r, day, {UUID(int=4)}, events, observed_at=r.coverage_end, alignment=align
    )
    assert align["source_observation_session"] == "2026-10-05"
    assert align["matched_membership_session"] == "2026-10-06"
    assert next(x for x in rows if x.security_sid == UUID(int=3)).effective_to == day
    for observed, changes in [({UUID(int=4)}, []), ({UUID(int=5)}, events)]:
        with pytest.raises(ValueError, match="observation_conflict"):
            reconcile_event_tail(r, day, observed, changes, observed_at=r.coverage_end)


def test_directory_date_is_separate_and_conflicting_dates_are_rejected():
    assert listing_directory_session(b"File Creation Time: 1006202621:31||||") == date(2026, 10, 6)
    with pytest.raises(ValueError, match="dates_differ"):
        listing_directory_session(
            b"File Creation Time: 1006202621:31", b"File Creation Time: 1005202621:31"
        )


def test_unreviewed_second_venue_cannot_be_published():
    from unittest.mock import MagicMock

    c = MagicMock()
    c.execute.return_value.all.return_value = []
    existing = [dict(listing_sid=UUID(int=1), venue_mic="XNAS")]
    with pytest.raises(ValueError, match="requires_dated_review"):
        require_reviewed_listing_change(c, UUID(int=9), UUID(int=2), existing)
    c.execute.return_value.all.return_value = [(UUID(int=1), UUID(int=2))]
    require_reviewed_listing_change(c, UUID(int=9), UUID(int=2), existing)


@pytest.mark.parametrize(
    "mismatch", [{"currency": "CAD"}, {"market_key": "CA"}, {"calendar_key": "XTSE"}]
)
def test_listing_transition_cannot_merge_currency_or_market(mismatch):
    from unittest.mock import MagicMock

    c = MagicMock()
    c.execute.return_value.all.return_value = [(UUID(int=1), UUID(int=2))]
    existing = [dict(listing_sid=UUID(int=1), venue_mic="XNAS", **mismatch)]
    with pytest.raises(ValueError, match="market_currency_mismatch"):
        require_reviewed_listing_change(c, UUID(int=9), UUID(int=2), existing)


def test_frozen_pre_transfer_signal_rechecks_same_source_graph_and_rejects_revision():
    from dataclasses import replace

    from style_rotation.data.security_history import (
        ListingTransitionEvidence,
        SecurityHistoryReference,
    )
    from style_rotation.data.unified import AssetDataReference
    from style_rotation.experiment.run_context import RunContextError, RunContextService

    known = datetime(2026, 10, 7, tzinfo=UTC)
    sid = UUID(int=1)
    first = AssetDataReference(sid, UUID(int=2), "market_daily_bar", UUID(int=3), "old", known)
    second = replace(
        first, listing_sid=UUID(int=4), dataset_revision_id=UUID(int=5), revision_fingerprint="new"
    )
    transition = ListingTransitionEvidence(
        first.listing_sid, second.listing_sid, date(2026, 10, 6), known, UUID(int=6), "receipt"
    )
    frozen = SecurityHistoryReference(
        sid, date(2026, 10, 2), known, (first, second), (), (transition,)
    )

    class Assets:
        changed = False

        def security_references(self, sids, *, as_of, known_at):
            assert as_of == date(2026, 10, 6)
            value = replace(frozen, as_of=as_of, knowledge_cutoff=known_at)
            if self.changed:
                value = replace(
                    value, parts=(first, replace(second, revision_fingerprint="revised"))
                )
            return {sid: value}

    service = object.__new__(RunContextService)
    service._unified_assets = Assets()
    context = SimpleNamespace(
        activation_channel="research_us_stock_sp500_historical",
        unified_valuation=(frozen,),
        unified_catalog=(),
        unified_investment=None,
        available_security_sids=(sid,),
        lifecycle_events=(),
        window=SimpleNamespace(result_end_session=date(2026, 10, 2)),
    )
    service.require_current_unified_inputs(context)
    service._unified_assets.changed = True
    with pytest.raises(RunContextError, match="unified_inputs_changed_recompile"):
        service.require_current_unified_inputs(context)
