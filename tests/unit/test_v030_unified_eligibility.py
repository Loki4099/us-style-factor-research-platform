from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import MemberInterval, MembershipReference
from style_rotation.experiment.unified_eligibility import AssetAvailability, qualify_investment

A, B, U = UUID(int=1), UUID(int=2), UUID(int=3)
D = tuple(date(2026, 1, 1) + timedelta(days=i) for i in range(8))


def history(intervals):
    ref = MembershipReference(
        U, UUID(int=4), "a" * 64, D[0], D[-1], datetime(2026, 9, 30, tzinfo=UTC), intervals
    )
    return InvestmentScope("historical_pool", U).timeline(
        None, start=D[0], end=D[-1], membership_reference=ref
    )


def asset(sid, days=D, trade=None):
    return AssetAvailability(sid, "b" * 64, days, days if trade is None else trade)


def qualify(selection, available, history=2, model=0, **kw):
    return qualify_investment(
        selection,
        available,
        sessions=D,
        factor_history_sessions=history,
        model_readiness_sessions=model,
        **kw,
    )


def test_pre_entry_history_is_used_and_exit_does_not_destroy_history():
    selected = history((MemberInterval(A, D[3], D[5]), MemberInterval(A, D[6])))
    result = qualify(selected, (asset(A),))
    assert result.timeline.factor_ready_counts == (0, 0, 0, 1, 1, 0, 1, 1)
    assert result.timeline.expected_member_counts == (0, 0, 0, 1, 1, 0, 1, 1)
    assert not result.timeline.decision_qualified[5]
    assert result.timeline.decision_qualified[6]


def test_manual_set_waits_for_every_asset_without_inheriting_index_dates():
    selected = InvestmentScope("manual_members", security_sids=(A, B)).timeline(
        None, start=D[0], end=D[-1]
    )
    result = qualify(selected, (asset(A), asset(B, D[2:])), model=1)
    assert result.timeline.start_qualified == (False, False, False, False, False, True, True, True)
    assert result.timeline.expected_member_counts == (2,) * 8
    assert result.timeline.required_start_population(0) == 2
    incomplete = qualify(selected, (asset(A),))
    assert not any(incomplete.timeline.start_qualified)
    assert incomplete.timeline.selected_security_count == 2


def test_missing_price_resets_warmup_but_suspension_retains_valid_history():
    selected = history((MemberInterval(A, D[0]),))
    missing = qualify(selected, (asset(A, D[:3] + D[4:]),))
    suspended = qualify(selected, (asset(A, trade=D[:3] + D[4:]),))
    assert missing.timeline.factor_ready_counts == (0, 0, 1, 0, 0, 0, 1, 1)
    assert suspended.timeline.factor_ready_counts == (0, 0, 1, 0, 1, 1, 1, 1)
    assert missing.timeline.expected_member_counts == (1,) * 8


def test_missing_member_does_not_shrink_quality_denominator():
    selected = history((MemberInterval(A, D[0]), MemberInterval(B, D[0])))
    strict = qualify(selected, (asset(A),))
    allowed = qualify(selected, (asset(A),), minimum_member_coverage_ratio=0.5)
    assert strict.timeline.expected_member_counts == (2,) * 8
    assert not any(strict.timeline.start_qualified)
    assert allowed.timeline.start_qualified[2]
    assert strict.fingerprint != allowed.fingerprint


def test_duplicate_facts_and_missing_dates_are_not_silently_normalized():
    with pytest.raises(ValueError, match="not_canonical"):
        asset(A, (D[0], D[0]))
    selected = history((MemberInterval(A, D[0]),))
    # A security may trade even when our data source is missing its prices.
    unavailable = qualify(selected, (asset(A, D[:2], D),))
    assert unavailable.timeline.active_counts == (1, 1, 0, 0, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="duplicate"):
        qualify(selected, (asset(A), asset(A)))
    original = qualify(selected, (asset(A),))
    assert (
        original.fingerprint
        != qualify(selected, (replace(asset(A), source_fingerprint="c" * 64),)).fingerprint
    )


@pytest.mark.parametrize("historical", [False, True])
def test_replay_and_freshness_keep_missing_members_and_do_not_read_heads(historical):
    from types import SimpleNamespace

    from style_rotation.data.asset_availability import AssetAvailabilityReference, read_availability
    from style_rotation.experiment.unified_eligibility import (
        ResolvedInvestmentEligibility,
        replay_investment_eligibility,
        require_current_investment_inputs,
    )

    selected = (
        history((MemberInterval(A, D[0]),))
        if historical
        else InvestmentScope("manual_members", security_sids=(A,)).timeline(
            None, start=D[0], end=D[-1]
        )
    )

    def forbidden(*args):
        raise AssertionError("replay read a head")

    assets = SimpleNamespace(status_reference=forbidden, membership_reference=forbidden)
    item = read_availability(assets, AssetAvailabilityReference(A, None, None), sessions=D)
    resolved = ResolvedInvestmentEligibility(qualify(selected, (item.availability,)), (item,))
    assert replay_investment_eligibility(assets, resolved) == resolved
    assert resolved.qualification.timeline.expected_member_counts == (1,) * len(D)
    with pytest.raises(ValueError, match="projection_changed"):
        replay_investment_eligibility(
            assets, replace(resolved, asset_inputs=(replace(item, unknown_trading_sessions=()),))
        )
    with pytest.raises(ValueError, match="security_scope_differs"):
        replay_investment_eligibility(assets, replace(resolved, asset_inputs=()))

    def missing(*args):
        raise LookupError("asset_status_head_missing")

    def missing_price(*args, **kwargs):
        raise LookupError("security_history_missing")

    assets.security_reference = missing_price
    assets.status_reference = missing
    assets.membership_reference = lambda _: selected.membership_reference
    require_current_investment_inputs(assets, resolved)
    assets.status_reference = lambda _: object()
    with pytest.raises(ValueError, match="status_changed_recompile"):
        require_current_investment_inputs(assets, resolved)

    def missing_price(*args, **kwargs):
        raise LookupError("security_history_missing")

    assets.security_reference = missing_price
    assets.status_reference = missing
    if historical:
        assets.membership_reference = lambda _: replace(
            selected.membership_reference, content_fingerprint="f" * 64
        )
        with pytest.raises(ValueError, match="membership_changed_recompile"):
            require_current_investment_inputs(assets, resolved)
    else:
        assets.membership_reference = forbidden
        require_current_investment_inputs(assets, resolved)


def test_late_etf_does_not_delay_dynamic_pool_but_manual_selection_waits():
    selected = history((MemberInterval(A, D[0]), MemberInterval(B, D[5])))
    facts = (asset(A), asset(B, D[5:]))
    dynamic = qualify(selected, facts, model=1, minimum_member_coverage_ratio=0.0)
    assert dynamic.timeline.start_qualified[3]
    assert selected.members(D[4]) == (A,)
    assert dynamic.timeline.factor_ready_counts[5:7] == (1, 1)
    assert dynamic.timeline.factor_ready_counts[7] == 2
    manual = InvestmentScope("manual_members", security_sids=(A, B)).timeline(
        None, start=D[0], end=D[-1]
    )
    assert not any(qualify(manual, facts, model=1).timeline.start_qualified)
