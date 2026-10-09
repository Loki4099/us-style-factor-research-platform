"""Dated official tail reconciliation; endpoint equality alone cannot fill a gap."""

from collections import defaultdict
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import insert, select, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.member_repair import canonical_security
from style_rotation.data.ingestion.membership import (
    MemberChange,
    SymbolEvidence,
    correct_intervals,
    issuer_names_agree,
    resolve_event_identity,
)
from style_rotation.data.membership_history import MemberInterval
from style_rotation.persistence.v024_schema import V024_METADATA


def reconcile_event_tail(
    reference, target, observed, resolved_events, *, observed_at=None, alignment=None
):
    """Preserve the prior timeline, apply every dated change, then check current observation."""
    if target <= reference.coverage_end:
        raise ValueError("membership_event_tail_not_forward")
    groups = defaultdict(list)
    # Normalize dated identity links without changing any previously covered member set.
    extended = replace(reference, coverage_end=target)
    for row in extended.timeline(start=reference.coverage_start, end=target):
        groups[row.security_sid].append(
            (
                row.effective_from,
                None if row.effective_to == target + timedelta(days=1) else row.effective_to,
            )
        )
    changes = defaultdict(list)
    for sid, event in resolved_events:
        if not reference.coverage_end < event.effective_date <= target:
            raise ValueError("membership_event_outside_tail")
        links = [asdict(i) for i in reference.identities]
        sid = UUID(
            canonical_security(
                sid, event.effective_date, links, known_at=reference.knowledge_cutoff_at
            )
        )
        changes[sid].append(event)
    rows = []
    for sid in sorted(set(groups) | set(changes), key=str):
        # The identity has already been resolved. Symbol changes do not create a new security.
        events = tuple(replace(e, symbol=str(sid)) for e in changes[sid])
        for start, end in correct_intervals(tuple(groups[sid]), events):
            rows.append(MemberInterval(sid, start, end))
    candidate = replace(extended, intervals=tuple(rows), identities=())
    links = [asdict(i) for i in reference.identities]
    observed_at = observed_at or target
    if not reference.coverage_start <= observed_at <= target:
        raise ValueError("membership_observation_outside_reconciled_window")
    expected = {
        UUID(canonical_security(s, observed_at, links, known_at=reference.knowledge_cutoff_at))
        for s in observed
    }
    matched_at = observed_at
    if set(candidate.members(observed_at)) != expected:
        # A closing ETF basket can already reflect the next opening rebalance.
        # Only dated official changes, exact full-set equality, and an adjacent
        # legal session may explain this; never shift the source date blindly.
        from style_rotation.data.calendar import XNYSCalendarGenerator

        following = (
            XNYSCalendarGenerator().generate(observed_at + timedelta(days=1), target).sessions
            if observed_at < target
            else ()
        )
        if not following:
            raise ValueError("membership_official_events_observation_conflict")
        matched_at = following[0].session_date
        if (
            not any(e.effective_date == matched_at for _, e in resolved_events)
            or set(candidate.members(matched_at)) != expected
        ):
            raise ValueError("membership_official_events_observation_conflict")
    if alignment is not None:
        alignment.update(
            source_observation_session=str(observed_at),
            matched_membership_session=str(matched_at),
            policy="dated_events_exact_close_basket_alignment_v1",
        )
    if candidate.timeline(
        start=reference.coverage_start, end=reference.coverage_end
    ) != reference.timeline(start=reference.coverage_start, end=reference.coverage_end):
        raise ValueError("membership_event_tail_rewrites_baseline")
    return tuple(rows)


def publish_event_extension(engine, reference, production, observed, *, observed_at=None):
    from style_rotation.data.ingestion.membership_monitor import monitor_window, scan_membership

    start, end = monitor_window(reference.coverage_end, production.coverage_end)
    scan = scan_membership(engine, reference.universe_id, start, end)
    if not scan["archive_reaches_window_start"] or scan["review_required"]:
        raise ValueError("membership_event_archive_incomplete_or_unreviewed")
    resolved, parents, evidence = [], set(), []
    with engine.connect() as c:
        identifiers = tuple(
            SymbolEvidence(
                str(r.security_sid), r.identifier_value, r.identifier_type, r.valid_from, r.valid_to
            )
            for r in c.execute(
                text(
                    "SELECT security_sid,identifier_value,identifier_type,valid_from,valid_to "
                    "FROM catalog.identifier_interval"
                )
            )
        )
        names = dict(c.execute(text("SELECT security_sid,name FROM catalog.security")).all())
        for article in scan["articles"]:
            parents.add(
                c.scalar(
                    text("SELECT artifact_id FROM data.source_snapshot WHERE snapshot_id=:id"),
                    dict(id=article["snapshot_id"]),
                )
            )
            for event in article.get("events", ()):
                effective = event["effective_date"]
                effective = (
                    date.fromisoformat(effective) if isinstance(effective, str) else effective
                )
                if not reference.coverage_end < effective <= production.coverage_end:
                    continue
                from style_rotation.data.ingestion.member_identity_review import (
                    reviewed_event_identity,
                )

                reviewed = reviewed_event_identity(c, reference.universe_id, event)
                identity = resolve_event_identity(event["symbol"], effective, identifiers)
                if reviewed is not None:
                    sid, identity_parents = reviewed
                    if (
                        identity.status == "identifier_interval_at_event"
                        and UUID(identity.security_sid) != sid
                    ):
                        raise ValueError("membership_event_review_identifier_conflict")
                    parents.update(identity_parents)
                else:
                    sid = UUID(identity.security_sid) if identity.security_sid else None
                    if identity.status != "identifier_interval_at_event" or not issuer_names_agree(
                        event["company"], names.get(sid) or ""
                    ):
                        from style_rotation.data.ingestion.member_identity_review import (
                            capture_event_identity_review,
                        )

                        sid, identity_parents = capture_event_identity_review(
                            engine, reference.universe_id, event, article, identity
                        )
                        parents.update(identity_parents)
                published = event["published_date"]
                published = (
                    date.fromisoformat(published) if isinstance(published, str) else published
                )
                parsed = MemberChange(
                    effective,
                    event["action"],
                    event["symbol"],
                    event["company"],
                    published,
                    event["source_url"],
                )
                resolved.append((sid, parsed))
                evidence.append(
                    dict(security_sid=str(sid), event=event, content_hash=article["content_hash"])
                )
        for archive in scan.get("archives", (scan["archive"],)):
            parents.add(
                c.scalar(
                    text("SELECT artifact_id FROM data.source_snapshot WHERE snapshot_id=:id"),
                    dict(id=archive["snapshot_id"]),
                )
            )
    alignment = {}
    rows = reconcile_event_tail(
        reference,
        production.coverage_end,
        observed,
        resolved,
        observed_at=observed_at,
        alignment=alignment,
    )
    now = datetime.now(UTC)
    disclosure = dict(
        policy="official_dated_event_tail_v1",
        base_membership_revision=str(reference.membership_revision_id),
        production_fact_release=str(production.asset_pool_revision_id),
        through=str(production.coverage_end),
        observation_session=str(observed_at or production.coverage_end),
        observation_alignment=alignment,
        observation_membership_revision=str(production.membership_revision_id),
        baseline_verified_through=str(reference.coverage_end),
        events=evidence,
        archive_evidence=scan.get("archives", [scan["archive"]]),
        provider_pit_claim=False,
        knowledge="retrospective_official_event_reconciliation",
    )
    import json

    disclosure = json.loads(json.dumps(disclosure, default=str))
    fp = sha256_hexdigest(dict(disclosure=disclosure, rows=rows))
    rid, aid = (
        uuid5(NAMESPACE_URL, prefix + fp)
        for prefix in ("event-membership:", "event-membership-artifact:")
    )
    t = V024_METADATA.tables
    revisions, intervals = t["data.membership_revision"], t["data.universe_membership_interval"]
    with engine.begin() as c:
        if (
            c.scalar(
                select(revisions.c.membership_revision_id).where(
                    revisions.c.membership_revision_id == rid
                )
            )
            is None
        ):
            for old in (reference.membership_revision_id, production.membership_revision_id):
                parents.add(
                    c.scalar(
                        select(revisions.c.artifact_id).where(
                            revisions.c.membership_revision_id == old
                        )
                    )
                )
            c.execute(
                insert(t["lineage.artifact"]).values(
                    artifact_id=aid,
                    artifact_type="membership_revision",
                    artifact_key="event-membership:" + fp,
                    semantic_fingerprint=fp,
                    content_hash=fp,
                    metadata_document=disclosure,
                    published_at=now,
                )
            )
            for ordinal, parent in enumerate(sorted(parents, key=str)):
                if parent is None:
                    raise ValueError("membership_event_source_artifact_missing")
                c.execute(
                    insert(t["lineage.artifact_dependency"]).values(
                        artifact_dependency_id=uuid5(aid, str(parent)),
                        artifact_id=aid,
                        depends_on_artifact_id=parent,
                        role="dated_membership_evidence",
                        ordinal=ordinal,
                    )
                )
            # JSON stores dates as text; interval columns remain dates.
            c.execute(
                insert(revisions).values(
                    membership_revision_id=rid,
                    universe_definition_id=reference.universe_id,
                    artifact_id=aid,
                    knowledge_cutoff_at=now,
                    coverage_start=reference.coverage_start,
                    coverage_end=production.coverage_end,
                    content_fingerprint=fp,
                    disclosure_document=disclosure,
                )
            )
            c.execute(
                insert(intervals),
                [
                    dict(
                        membership_revision_id=rid,
                        universe_definition_id=reference.universe_id,
                        **asdict(row),
                        known_at=now,
                        knowledge_class="retrospective_official_event_reconciliation",
                        source_fingerprint=fp,
                    )
                    for row in rows
                ],
            )
    return SimpleNamespace(membership_revision_id=rid, universe_definition_id=reference.universe_id)
