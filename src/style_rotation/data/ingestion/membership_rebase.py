"""Rebind historical consumers to canonical membership without inventing asset status.

Missing status/price admission remains a separate disclosed data-availability gap;
it is never written back as an index deletion.
"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from style_rotation.data.baseline import (
    ResearchAssetBinding,
    ResearchAssetStateRow,
    V024BaselineRepository,
)
from style_rotation.data.membership_history import pin_membership


def rebuild_member_flags(states, reference, *, start, end):
    ranges = defaultdict(list)
    for member in reference.timeline(start=start, end=end):
        ranges[member.security_sid].append((member.effective_from, member.effective_to))
    result = []
    changed = []
    for state in states:
        lo = max(start, state.effective_from)
        hi = min(end + timedelta(days=1), state.effective_to)
        if lo >= hi:
            continue
        cuts = sorted(
            {lo, hi}
            | {
                d
                for interval in ranges[state.security_sid]
                for d in interval
                if d is not None and lo < d < hi
            }
        )
        for a, b in zip(cuts[:-1], cuts[1:], strict=True):
            member = any(x <= a < y for x, y in ranges[state.security_sid])
            reasons = set(state.reason_codes) - {"historical_member_exit_holding_only"}
            if not member and state.has_usable_market_data:
                reasons.add("historical_member_exit_holding_only")
            result.append(
                ResearchAssetStateRow(
                    state.security_sid,
                    state.listing_sid,
                    a,
                    b,
                    tuple(sorted(reasons)),
                    member,
                    state.has_usable_market_data,
                    state.is_tradable,
                    state.valuation_state,
                )
            )
            if member != state.is_member:
                changed.append(
                    dict(
                        security_sid=str(state.security_sid),
                        start=str(a),
                        end_exclusive=str(b),
                        was_member=state.is_member,
                        is_member=member,
                    )
                )
    current_members = set(reference.members(end))
    represented = {
        s.security_sid for s in result if s.is_member and s.effective_from <= end < s.effective_to
    }
    unavailable = sorted(map(str, current_members - represented))
    return tuple(result), dict(
        changed_intervals=changed,
        members_without_admitted_state=unavailable,
        missing_state_policy="not_admitted_for_calculation_membership_retained",
    )


def rebase_research_membership(engine, pools, lane):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("membership_rebase_requires_candidate")
    old = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    reference = pin_membership(engine, old.universe_definition_id)
    if old.membership_revision_id == reference.membership_revision_id:
        return dict(status="already_current", revision=str(old.asset_pool_revision_id))
    if reference.coverage_start > old.coverage_start or reference.coverage_end < old.coverage_end:
        raise ValueError("membership_rebase_waiting_for_full_consumer_window")
    states, changes = rebuild_member_flags(
        old.asset_states, reference, start=old.coverage_start, end=old.coverage_end
    )
    now = datetime.now(UTC)
    from sqlalchemy import text

    with engine.connect() as c:
        disclosure = c.scalar(
            text(
                "SELECT disclosure_document FROM data.quality_gate_assessment "
                "WHERE quality_gate_id=:id"
            ),
            dict(id=old.quality_gate_id),
        )
    repo = V024BaselineRepository(engine)
    published = repo.publish_research_asset_pool(
        universe_definition_id=reference.universe_id,
        membership_revision_id=reference.membership_revision_id,
        bindings=tuple(
            ResearchAssetBinding(
                b.dataset_role,
                b.data_category,
                b.dataset_key,
                b.dataset_revision_id,
                b.quality_assessment_id,
            )
            for b in old.bindings
        ),
        asset_states=states,
        knowledge_cutoff_at=now,
        coverage_start=old.coverage_start,
        coverage_end=old.coverage_end,
        activation_channel=lane.research_source_channel,
        disclosure_document={
            **disclosure,
            "membership_policy": "canonical_membership_rebase_v1",
            "prior_release": str(old.asset_pool_revision_id),
            "historical_results_unchanged": False,
            "canonical_membership_revision": str(reference.membership_revision_id),
            "membership_rebase": changes,
            "provider_pit_claim": False,
        },
    )
    generation = repo.compare_and_swap_asset_pool_head(
        usage_profile="research_backtest",
        activation_channel=lane.research_source_channel,
        asset_pool_revision_id=published.asset_pool_revision_id,
        expected_generation=old.head_generation,
        activated_at=now,
    )
    return dict(
        status="rebased",
        revision=str(published.asset_pool_revision_id),
        generation=generation,
        **changes,
    )
