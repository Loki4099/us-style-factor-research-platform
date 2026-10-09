"""Advance the single reconciled membership head from retained daily observations.

Never let a legacy consumer's stale member copy become the next source of truth.
An observation gap or member change requires dated change evidence, not projection.
"""

import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.ingestion.historical_continuation import publish_continued_membership
from style_rotation.data.ingestion.member_repair import canonical_security
from style_rotation.data.membership_history import pin_membership


def require_unchanged_observation(reference, rows, day):
    days = (
        XNYSCalendarGenerator().generate(reference.coverage_end + timedelta(days=1), day).sessions
    )
    if [s.session_date for s in days] != [day]:
        raise ValueError("unified_membership_missing_daily_observation")
    links = [asdict(i) for i in reference.identities]
    current = {
        UUID(canonical_security(sid, day, links, known_at=reference.knowledge_cutoff_at))
        for sid in rows
    }
    if current != set(reference.members(reference.coverage_end)):
        raise ValueError("unified_membership_change_requires_dated_events")
    return current


def verified_member_through(engine, reference):
    """A price release date must not extend the date of its member observation."""
    with engine.connect() as c:
        document = c.scalar(
            text(
                "SELECT disclosure_document FROM data.membership_revision "
                "WHERE membership_revision_id=:r"
            ),
            dict(r=reference.membership_revision_id),
        )
        if document.get("policy") != "consecutive_production_membership_observation_v1":
            return reference.coverage_end
        observed = c.scalar(
            text(
                "SELECT m.coverage_end FROM data.asset_pool_release p "
                "JOIN data.membership_revision m "
                "USING(membership_revision_id) WHERE p.asset_pool_revision_id=:p"
            ),
            dict(p=document["production_fact_release"]),
        )
    if observed is None:
        raise ValueError("membership_observation_date_missing")
    return min(reference.coverage_end, observed)


def require_observation_matches_history(reference, rows, observed_at):
    if not reference.coverage_start <= observed_at <= reference.coverage_end:
        raise ValueError("membership_observation_outside_verified_history")
    links = [asdict(i) for i in reference.identities]
    observed = {
        UUID(canonical_security(sid, observed_at, links, known_at=reference.knowledge_cutoff_at))
        for sid in rows
    }
    if observed != set(reference.members(observed_at)):
        raise ValueError("membership_same_date_observation_conflict")


def aligned_observation_day(engine, reference, observation_revision, day):
    # The receipt proves dated next-open events for this closing observation
    # date. A repeated fetch gets a new ID, but must still match the entire
    # independently verified member set; callers try the literal date first.
    with engine.connect() as c:
        disclosure = c.scalar(
            text(
                "SELECT disclosure_document FROM data.membership_revision WHERE "
                "membership_revision_id=:r"
            ),
            dict(r=reference.membership_revision_id),
        )
    alignment = (disclosure or {}).get("observation_alignment", {})
    if (
        alignment.get("source_observation_session") == str(day)
        and alignment.get("policy") == "dated_events_exact_close_basket_alignment_v1"
    ):
        from datetime import date

        day = date.fromisoformat(alignment["matched_membership_session"])
    return day


def verify_latest_bound_observation(engine, pools, lane, reference):
    production = pools.resolve(
        profile="production_current", activation_channel=lane.activation_channel
    )
    with engine.connect() as c:
        day = c.scalar(
            text(
                "SELECT coverage_end FROM data.membership_revision WHERE membership_revision_id=:r"
            ),
            dict(r=production.membership_revision_id),
        )
        rows = c.scalars(
            text(
                "SELECT security_sid FROM data.universe_membership_interval "
                "WHERE membership_revision_id=:r AND effective_from<=:day "
                "AND (effective_to IS NULL OR effective_to>:day)"
            ),
            dict(r=production.membership_revision_id, day=day),
        ).all()
    try:
        require_observation_matches_history(reference, rows, day)
    except ValueError as error:
        if str(error) != "membership_same_date_observation_conflict":
            raise
        matched = aligned_observation_day(engine, reference, production.membership_revision_id, day)
        if matched == day:
            raise
        require_observation_matches_history(reference, rows, matched)


def advance_membership_head(engine, pools, lane, target):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("unified_membership_requires_candidate")
    history = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    reference = pin_membership(engine, history.universe_definition_id)
    advanced = []
    verified = verified_member_through(engine, reference)
    if verified < reference.coverage_end:
        reference = replace(reference, coverage_end=verified)
    while reference.coverage_end < target:
        sessions = (
            XNYSCalendarGenerator()
            .generate(reference.coverage_end + timedelta(days=1), target)
            .sessions
        )
        if not sessions:
            break
        day = sessions[0].session_date
        with engine.connect() as c:
            observed = c.scalar(
                text(
                    "SELECT asset_pool_revision_id FROM data.asset_pool_release "
                    "WHERE usage_profile='production_current' AND activation_channel=:channel "
                    "AND coverage_end=:day ORDER BY knowledge_cutoff_at DESC LIMIT 1"
                ),
                dict(channel=lane.activation_channel, day=day),
            )
        if observed is None:
            # A normal restart may have only the latest observation. Rebuild the
            # intervening dates from official events, never from endpoint equality.
            with engine.connect() as c:
                observed = c.scalar(
                    text(
                        "SELECT asset_pool_revision_id FROM data.asset_pool_release "
                        "WHERE usage_profile='production_current' AND activation_channel=:channel "
                        "AND coverage_end=:day ORDER BY knowledge_cutoff_at DESC LIMIT 1"
                    ),
                    dict(channel=lane.activation_channel, day=target),
                )
            if observed is None:
                raise ValueError("unified_membership_missing_daily_observation")
            day = target
        production = pools.resolve(
            profile="production_current",
            activation_channel=lane.activation_channel,
            asset_pool_revision_id=observed,
        )
        with engine.connect() as c:
            observed_at = c.scalar(
                text(
                    "SELECT coverage_end FROM data.membership_revision "
                    "WHERE membership_revision_id=:r"
                ),
                dict(r=production.membership_revision_id),
            )
            if observed_at is None:
                raise ValueError("membership_observation_date_missing")
            members = set(
                c.execute(
                    text(
                        "SELECT security_sid FROM data.universe_membership_interval "
                        "WHERE membership_revision_id=:r AND effective_from<=:day "
                        "AND (effective_to IS NULL OR effective_to>:day)"
                    ),
                    dict(r=production.membership_revision_id, day=observed_at),
                ).scalars()
            )
        try:
            if observed_at != day:
                raise ValueError("unified_membership_missing_daily_observation")
            canonical = require_unchanged_observation(reference, members, day)
            event_extension = False
        except ValueError as error:
            if str(error) not in {
                "unified_membership_missing_daily_observation",
                "unified_membership_change_requires_dated_events",
            }:
                raise
            from style_rotation.data.ingestion.membership_events import publish_event_extension

            published = publish_event_extension(
                engine, reference, production, members, observed_at=observed_at
            )
            canonical = set(
                pin_membership(
                    engine, reference.universe_id, revision_id=published.membership_revision_id
                ).members(day)
            )
            event_extension = True
        now = datetime.now(UTC)
        base = SimpleNamespace(
            membership_revision_id=reference.membership_revision_id,
            universe_definition_id=reference.universe_id,
            coverage_start=reference.coverage_start,
        )
        # Immutable child always copies the repaired canonical ancestor, never legacy history.
        if not event_extension:
            published = publish_continued_membership(engine, base, production, now)
        evidence = dict(
            policy="canonical_dated_event_reconciliation_v1"
            if event_extension
            else "canonical_daily_observation_reconciliation_v1",
            prior_membership=str(reference.membership_revision_id),
            production_release=str(production.asset_pool_revision_id),
            identity_reference=reference.fingerprint,
            member_count=len(canonical),
            differences=[],
            provider_pit_claim=False,
        )
        fingerprint = sha256_hexdigest(
            dict(
                left=published.membership_revision_id,
                right=production.membership_revision_id,
                day=day,
            )
        )
        check = uuid5(NAMESPACE_URL, "membership-reconciliation:" + fingerprint)
        with engine.begin() as c:
            current = (
                c.execute(
                    text(
                        "SELECT membership_revision_id,generation "
                        "FROM data.universe_membership_head "
                        "WHERE universe_definition_id=:u FOR UPDATE"
                    ),
                    dict(u=reference.universe_id),
                )
                .mappings()
                .one()
            )
            if current["membership_revision_id"] != reference.membership_revision_id:
                raise ValueError("unified_membership_head_changed_retry")
            c.execute(
                text("""INSERT INTO data.membership_reconciliation
                (reconciliation_id,left_revision_id,right_revision_id,coverage_start,
                 coverage_end,result,evidence) VALUES (:id,:left,:right,:day,:day,'matched',
                 CAST(:evidence AS jsonb)) ON CONFLICT DO NOTHING"""),
                dict(
                    id=check,
                    left=published.membership_revision_id,
                    right=production.membership_revision_id,
                    day=day,
                    evidence=json.dumps(evidence),
                ),
            )
            c.execute(
                text("""UPDATE data.universe_membership_head SET membership_revision_id=:r,
                reconciliation_id=:check,generation=generation+1,updated_at=now()
                WHERE universe_definition_id=:u AND generation=:generation"""),
                dict(
                    r=published.membership_revision_id,
                    check=check,
                    u=reference.universe_id,
                    generation=current["generation"],
                ),
            )
        reference = pin_membership(engine, reference.universe_id)
        advanced.append(str(day))
    # Same-date source revisions must also be checked when no extension is due.
    verify_latest_bound_observation(engine, pools, lane, reference)
    return dict(
        through=str(reference.coverage_end),
        revision=str(reference.membership_revision_id),
        advanced_sessions=advanced,
    )


def membership_consumers_current(engine, pools, lane, target):
    history = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    try:
        member = pin_membership(engine, history.universe_definition_id)
        verify_latest_bound_observation(engine, pools, lane, member)
    except (LookupError, ValueError):
        return False
    return (
        member.coverage_end >= target
        and verified_member_through(engine, member) >= target
        and history.membership_revision_id == member.membership_revision_id
    )


def reconcile_membership_consumers(engine, pools, lane, target):
    from style_rotation.data.ingestion.membership_rebase import rebase_research_membership

    head = advance_membership_head(engine, pools, lane, target)
    consumer = rebase_research_membership(engine, pools, lane)
    return dict(head=head, consumer=consumer)
