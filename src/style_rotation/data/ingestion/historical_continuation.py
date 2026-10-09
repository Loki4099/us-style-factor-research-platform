"""Runtime historical continuation from observations or reconciled dated membership.

No dated report files. A changed member set requires a normalized member-event
release; a current snapshot is never projected backward over skipped sessions.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pandas as pd
from sqlalchemy import insert, select, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import ResearchAssetStateRow, RevisionInput
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.ingestion.historical_prices import (
    append_verified_listing,
    canonical_from_facts,
)
from style_rotation.data.ingestion.historical_states import audit_state_price_coverage
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.persistence.v024_schema import V024_METADATA


def consecutive_unchanged(old_day, target, previous_members, current_members):
    days = [
        s.session_date
        for s in XNYSCalendarGenerator().generate(old_day + timedelta(days=1), target).sessions
    ]
    if days != [target]:
        raise ValueError("historical_continuation_requires_consecutive_session")
    if previous_members != current_members:
        raise ValueError("historical_member_change_requires_event_revision")
    return days


def next_observed_production(engine, pools, lane, old, latest):
    """Replay an existing daily observation; never manufacture a missed snapshot."""
    days = (
        XNYSCalendarGenerator()
        .generate(old.coverage_end + timedelta(days=1), latest.coverage_end)
        .sessions
    )
    if len(days) <= 1:
        return latest
    with engine.connect() as c:
        revision = c.scalar(
            text(
                "SELECT asset_pool_revision_id FROM data.asset_pool_release "
                "WHERE usage_profile='production_current' AND activation_channel=:channel "
                "AND coverage_end=:day AND knowledge_cutoff_at<=:known "
                "ORDER BY knowledge_cutoff_at DESC LIMIT 1"
            ),
            dict(
                channel=lane.activation_channel,
                day=days[0].session_date,
                known=latest.knowledge_cutoff_at,
            ),
        )
    if revision is None:
        if reviewed_membership(engine, old, latest) is not None:
            return latest
        raise ValueError("historical_continuation_missing_daily_observation")
    return pools.resolve(
        profile="production_current",
        activation_channel=lane.activation_channel,
        asset_pool_revision_id=revision,
    )


def prepare_continuation(engine, old, new):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("historical_continuation_requires_candidate")
    reviewed = reviewed_membership(engine, old, new)
    if reviewed is not None:
        with engine.connect() as c:
            prior_disclosure = c.scalar(
                text(
                    "SELECT disclosure_document FROM data.quality_gate_assessment "
                    "WHERE quality_gate_id=:id"
                ),
                dict(id=old.quality_gate_id),
            )
        with engine.connect() as c:
            transitions = list(
                c.execute(
                    text(
                        "SELECT security_sid,from_listing_sid,to_listing_sid,effective_from "
                        "FROM catalog.listing_transition WHERE known_at<=:known"
                    ),
                    dict(known=new.knowledge_cutoff_at),
                ).mappings()
            )
        return prepare_reviewed_continuation(
            old,
            new,
            reviewed,
            prior_disclosure=prior_disclosure,
            listing_transitions=transitions,
        )
    with engine.connect() as c:
        disclosure = c.scalar(
            text(
                "SELECT disclosure_document FROM data.quality_gate_assessment "
                "WHERE quality_gate_id=:id"
            ),
            dict(id=old.quality_gate_id),
        )
        prior_id = disclosure.get("production_fact_release")
        if not prior_id:
            raise ValueError("historical_continuation_prior_production_missing")
        prior = (
            c.execute(
                text(
                    "SELECT membership_revision_id,coverage_end FROM data.asset_pool_release "
                    "WHERE asset_pool_revision_id=:id"
                ),
                dict(id=prior_id),
            )
            .mappings()
            .one()
        )
        if prior["coverage_end"] != old.coverage_end:
            raise ValueError("historical_continuation_prior_production_date_differs")

        def members(revision, day):
            return set(
                c.execute(
                    text(
                        "SELECT security_sid FROM data.universe_membership_interval "
                        "WHERE membership_revision_id=:id AND effective_from<=:day "
                        "AND (effective_to IS NULL OR effective_to>:day)"
                    ),
                    dict(id=revision, day=day),
                ).scalars()
            )

        sessions = consecutive_unchanged(
            old.coverage_end,
            new.coverage_end,
            members(prior["membership_revision_id"], old.coverage_end),
            members(new.membership_revision_id, new.coverage_end),
        )
    states = tuple(
        ResearchAssetStateRow(
            s.security_sid,
            s.listing_sid,
            s.effective_from,
            new.coverage_end + timedelta(days=1)
            if s.effective_to == old.coverage_end + timedelta(days=1)
            else s.effective_to,
            s.reason_codes,
            s.is_member,
            s.has_usable_market_data,
            s.is_tradable,
            s.valuation_state,
        )
        for s in old.asset_states
    )
    return dict(states=states, sessions=sessions, disclosure=disclosure)


def automatic_holding_prices(engine, security, start, target, lake):
    """Acquire missing held-asset prices inside the worker, raw first and replayable."""
    from urllib.parse import quote

    from curl_cffi import requests

    from style_rotation.data.ingestion.providers import capture_recent_http, parse_yahoo_facts
    from style_rotation.data.ingestion.repository import IngestionRepository

    with engine.connect() as c:
        symbols = set(
            c.execute(
                text(
                    "SELECT identifier_value FROM catalog.identifier_interval "
                    "WHERE security_sid=:id AND identifier_type IN "
                    "('acquisition_symbol_hint','acquisition_symbol_current','provider_symbol')"
                ),
                dict(id=security),
            ).scalars()
        )
        listings = (
            c.execute(
                text(
                    "SELECT l.listing_sid,l.currency,COALESCE((SELECT min(t.effective_from) "
                    "FROM catalog.listing_transition t WHERE t.to_listing_sid=l.listing_sid "
                    "AND t.known_at<=now()),l.valid_from) AS trading_start "
                    "FROM catalog.listing l WHERE l.security_sid=:id "
                    "AND l.venue_mic<>'UNRESOLVED' AND (l.valid_from IS NULL OR l.valid_from<=:hi) "
                    "AND (l.valid_to IS NULL OR l.valid_to>:hi) "
                    "AND NOT EXISTS(SELECT 1 FROM catalog.listing_transition t "
                    "WHERE t.from_listing_sid=l.listing_sid AND t.known_at<=now() "
                    "AND t.effective_from<=:hi) "
                    "AND NOT EXISTS(SELECT 1 FROM catalog.listing_transition t "
                    "WHERE t.to_listing_sid=l.listing_sid AND t.known_at<=now() "
                    "AND t.effective_from>:hi)"
                ),
                dict(id=security, lo=start, hi=target),
            )
            .mappings()
            .all()
        )
    if len(symbols) != 1 or len(listings) != 1:
        raise ValueError(
            f"automatic_holding_identity_requires_review:{security}:symbols={len(symbols)}:listings={len(listings)}"
        )
    symbol = symbols.pop()
    listing = listings[0]
    if listing["trading_start"] is not None:
        start = max(start, listing["trading_start"])
    repo = IngestionRepository(engine, lake)
    source = "yahoo_automatic_holding_tail_v1"
    repo.register_source(source, "yahoo_yfinance", "market_daily_bar", "yahoo-chart-v1")

    def stamp(d):
        return int(datetime.combine(d, datetime.min.time(), tzinfo=UTC).timestamp())

    end = target + timedelta(days=1)
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
        f"?period1={stamp(start)}&period2={stamp(end)}&interval=1d"
        "&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
    )
    with requests.Session(impersonate="chrome") as client:
        snapshot, raw, status = capture_recent_http(
            repo, client=client, url=url, series_key=source, subject_key=str(security)
        )
    if status != 200:
        raise ValueError("automatic_holding_source_unavailable")
    bars, actions = parse_yahoo_facts(
        raw.payload,
        listing_sid=listing["listing_sid"],
        symbol=symbol,
        start=start,
        end_exclusive=end,
    )
    if any(b.currency != listing["currency"] for b in bars):
        raise ValueError("automatic_holding_currency_differs")
    with engine.begin() as c:
        batch = IngestionRepository(c, lake)
        batch.append_bars(
            bars, source_key=source, snapshot_id=snapshot, parser_version="yahoo-chart-v1"
        )
        batch.append_actions(
            tuple(actions),
            source_key=source,
            snapshot_id=snapshot,
            parser_version="yahoo-chart-v1",
            evidence={"request_url": url},
        )
        fingerprint = c.scalar(
            text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
            dict(id=snapshot),
        )
    frame = canonical_from_facts(
        bars,
        actions,
        security_sid=security,
        coordinate_through=target,
        source_as_of_at=raw.fetched_at,
        source_fingerprint=fingerprint,
    )
    from style_rotation.data.security_distribution import read_distributions, apply_distribution_facts
    distributions = read_distributions(engine, [security], known_at=datetime.now(UTC)).get(security, ())
    frame = apply_distribution_facts(frame, distributions)
    return frame, RevisionInput(
        "source_snapshot", snapshot, fingerprint, "automatic_holding_tail", 0
    )


def extend_historical_market(engine, old, new, history, recent, continuation, *, asset_data_root=None):
    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

    history = history.copy()
    recent = recent.copy()
    for frame in (history, recent):
        frame["listing_sid"] = frame.listing_sid.astype(str)
        frame["security_sid"] = frame.security_sid.astype(str)
        frame["session_date"] = pd.to_datetime(frame.session_date)
    with engine.connect() as c:
        identities = {
            str(r[0]): str(r[1])
            for r in c.execute(text("SELECT listing_sid,security_sid FROM catalog.listing"))
        }
    groups = {str(k): v.copy() for k, v in history.groupby("listing_sid")}
    incoming = {str(k): v for k, v in recent.groupby("security_sid")}
    refs = []
    # Compatibility history must consume the corrected asset fact, not extend an
    # obsolete pre-event return chain. Never publish an alternate live history.
    if asset_data_root is not None:
        from style_rotation.data.security_distribution import read_distributions
        from style_rotation.data.unified import UnifiedAssetData
        distributions = read_distributions(engine,
            sorted({s.security_sid for s in continuation["states"]}, key=str),
            known_at=datetime.now(UTC), through=new.coverage_end)
        service = UnifiedAssetData(engine, asset_data_root, historical_assembly=True)
        for sid, events in distributions.items():
            for dest, group in list(groups.items()):
                if set(group.security_sid.astype(str)) != {str(sid)}:
                    continue
                markers = set(group.get("distribution_revision_id", pd.Series(dtype=str)).dropna())
                if all(str(event.revision_id) in markers for event in events):
                    continue
                ref = service.reference(dest, "market_daily_bar")
                corrected = service.read(ref)
                corrected = corrected.loc[pd.to_datetime(corrected.session_date).dt.date.le(new.coverage_end)]
                required = set(pd.to_datetime(group.session_date))
                if not required <= set(pd.to_datetime(corrected.session_date)):
                    raise ValueError("distribution_correction_would_lose_compatibility_history")
                if not all(str(event.revision_id) in set(corrected.get("distribution_revision_id", ())) for event in events):
                    raise ValueError("distribution_asset_correction_not_published")
                groups[dest] = corrected
                refs.append(RevisionInput("dataset_revision",ref.dataset_revision_id,ref.revision_fingerprint,"distribution_corrected_asset",len(refs)))
    lake = None
    active = [
        s
        for s in continuation["states"]
        if s.effective_to > old.coverage_end + timedelta(days=1)
        and s.effective_from <= new.coverage_end
    ]
    handled = set()
    for state in active:
        if not state.has_usable_market_data and not state.is_tradable:
            continue  # Keep the already-admitted quarantine; no fabricated bars.
        sid = str(state.security_sid)
        dest = str(state.listing_sid)
        if dest in handled:
            continue
        handled.add(dest)
        rows = incoming.get(sid)
        if dest not in groups:
            if (
                rows is None
                or set(rows.listing_sid.astype(str)) != {dest}
                or identities.get(dest) != sid
            ):
                raise ValueError("historical_continuation_new_listing_requires_admission")
            # Reuse raw-first, quality-gated production history on the exact listing.
            # The complete member tail is checked below before publication.
            groups[dest] = rows.copy()
            continue
        if rows is None:
            if lake is None:
                lake = DockerVolumeBlobStore()
            rows, ref = automatic_holding_prices(
                engine,
                state.security_sid,
                old.coverage_end - timedelta(days=20),
                new.coverage_end,
                lake,
            )
            refs.append(ref)
        source_ids = set(rows.listing_sid.astype(str))
        if len(source_ids) != 1:
            raise ValueError("historical_continuation_listing_ambiguous")
        groups[dest] = append_verified_listing(
            groups[dest], rows, security_by_listing=identities, source=source_ids.pop(), target=dest
        )
    combined = build_total_return_panel(
        pd.concat(groups.values(), ignore_index=True)
        .set_index(["listing_sid", "session_date"])
        .sort_index()
    ).reset_index()
    coverage = audit_state_price_coverage(
        continuation["states"], combined, continuation["sessions"], cutoff=old.coverage_end
    )
    if coverage["missing"]:
        raise ValueError("automatic_historical_valuation_not_current")
    return combined, refs


def publish_continued_membership(engine, old, new, now, continuation=None):
    """New immutable revision pins both consecutive snapshots and the member ancestor."""
    if continuation and continuation.get("membership") is not None:
        return continuation["membership"]
    t = V024_METADATA.tables
    revisions = t["data.membership_revision"]
    intervals = t["data.universe_membership_interval"]
    artifacts = t["lineage.artifact"]
    dependencies = t["lineage.artifact_dependency"]
    document = dict(
        policy="consecutive_production_membership_observation_v1",
        base_membership_revision=str(old.membership_revision_id),
        production_fact_release=str(new.asset_pool_revision_id),
        through=str(new.coverage_end),
        provider_pit_claim=False,
        knowledge="retrospective_current_snapshot_observation",
    )
    fp = sha256_hexdigest(document)
    rid = uuid5(NAMESPACE_URL, "continued-membership:" + fp)
    aid = uuid5(NAMESPACE_URL, "continued-membership-artifact:" + fp)
    with engine.begin() as c:
        if not c.scalar(
            select(revisions.c.membership_revision_id).where(
                revisions.c.membership_revision_id == rid
            )
        ):
            base = (
                c.execute(
                    select(revisions).where(
                        revisions.c.membership_revision_id == old.membership_revision_id
                    )
                )
                .mappings()
                .one()
            )
            production = c.scalar(
                select(revisions.c.artifact_id).where(
                    revisions.c.membership_revision_id == new.membership_revision_id
                )
            )
            c.execute(
                insert(artifacts).values(
                    artifact_id=aid,
                    artifact_type="membership_revision",
                    artifact_key="continued-membership:" + fp,
                    semantic_fingerprint=fp,
                    content_hash=fp,
                    metadata_document=document,
                    published_at=now,
                )
            )
            for index, (parent, role) in enumerate(
                (
                    (base["artifact_id"], "reviewed_membership_evidence"),
                    (production, "current_membership_observation"),
                )
            ):
                c.execute(
                    insert(dependencies).values(
                        artifact_dependency_id=uuid5(NAMESPACE_URL, f"{aid}:{parent}:{role}"),
                        artifact_id=aid,
                        depends_on_artifact_id=parent,
                        role=role,
                        ordinal=index,
                    )
                )
            c.execute(
                insert(revisions).values(
                    membership_revision_id=rid,
                    universe_definition_id=old.universe_definition_id,
                    artifact_id=aid,
                    knowledge_cutoff_at=now,
                    coverage_start=old.coverage_start,
                    coverage_end=new.coverage_end,
                    content_fingerprint=fp,
                    disclosure_document=document,
                )
            )
            rows = [
                dict(r)
                for r in c.execute(
                    select(intervals).where(
                        intervals.c.membership_revision_id == old.membership_revision_id
                    )
                ).mappings()
            ]
            for row in rows:
                row["membership_revision_id"] = rid
            c.execute(insert(intervals), rows)
    return SimpleNamespace(
        membership_revision_id=rid, universe_definition_id=old.universe_definition_id
    )


def reviewed_membership(engine, old, new):
    """Use an explicitly reviewed dated revision, never an undated current set.

    Only the reconciled head is eligible. A conflicting repaired head must not
    fall back to an older revision that happens to match the legacy consumer.
    """
    from style_rotation.data.membership_history import pin_membership

    with engine.connect() as c:
        rid = c.scalar(
            text(
                "SELECT r.membership_revision_id FROM data.universe_membership_head h "
                "JOIN data.membership_revision r USING(membership_revision_id) "
                "WHERE h.universe_definition_id=:universe "
                "AND r.coverage_start<=:start AND r.coverage_end>=:target"
            ),
            dict(
                universe=old.universe_definition_id,
                start=old.coverage_start,
                target=new.coverage_end,
            ),
        )
    if rid is None:
        return None
    reference = pin_membership(engine, old.universe_definition_id, revision_id=rid)
    previous = pin_membership(
        engine, old.universe_definition_id, revision_id=old.membership_revision_id
    )
    if reference.timeline(start=old.coverage_start, end=old.coverage_end) != previous.timeline(
        start=old.coverage_start, end=old.coverage_end
    ):
        raise ValueError("historical_continuation_review_rewrites_prior_membership")
    with engine.connect() as c:
        observed_at = c.scalar(
            text(
                "SELECT coverage_end FROM data.membership_revision WHERE membership_revision_id=:id"
            ),
            dict(id=new.membership_revision_id),
        )
        if (
            observed_at is None
            or not reference.coverage_start <= observed_at <= reference.coverage_end
        ):
            raise ValueError("historical_continuation_observation_outside_reviewed_history")
        current = set(
            c.execute(
                text(
                    "SELECT security_sid FROM data.universe_membership_interval "
                    "WHERE membership_revision_id=:id AND effective_from<=:day "
                    "AND (effective_to IS NULL OR effective_to>:day)"
                ),
                dict(id=new.membership_revision_id, day=observed_at),
            ).scalars()
        )
    from dataclasses import asdict
    from uuid import UUID

    from style_rotation.data.ingestion.member_repair import canonical_security

    current = {
        UUID(
            canonical_security(
                sid,
                observed_at,
                [asdict(link) for link in reference.identities],
                known_at=reference.knowledge_cutoff_at,
            )
        )
        for sid in current
    }
    from style_rotation.data.ingestion.membership_head import aligned_observation_day

    if set(reference.members(observed_at)) != current:
        membership_day = aligned_observation_day(
            engine, reference, new.membership_revision_id, observed_at
        )
        if set(reference.members(membership_day)) != current:
            raise ValueError("historical_continuation_review_current_members_differ")
    return reference


def prepare_reviewed_continuation(
    old, new, reference, *, prior_disclosure=None, listing_transitions=()
):
    """Replay real membership dates while retaining exit holdings and quarantines."""
    from style_rotation.data.ingestion.historical_states import extend_historical_states

    memberships = {}
    for interval in reference.timeline(start=old.coverage_start, end=new.coverage_end):
        memberships.setdefault(interval.security_sid, []).append(
            (interval.effective_from, interval.effective_to)
        )
    admissions = {
        sid: min(a for a, _ in intervals if old.coverage_end < a <= new.coverage_end)
        for sid, intervals in memberships.items()
        if any(old.coverage_end < a <= new.coverage_end for a, _ in intervals)
    }
    # This continuation may admit a re-entry on an already verified coordinate.
    # New securities require independently verified listing/status/price admission.
    listings = {}
    by_security = {}
    for state in old.asset_states:
        by_security.setdefault(state.security_sid, []).append(state)
    for sid, rows in by_security.items():
        rows.sort(key=lambda state: state.effective_from)
        for left, right in zip(rows, rows[1:], strict=False):
            if left.listing_sid == right.listing_sid:
                continue
            if left.effective_to != right.effective_from or not any(
                t["security_sid"] == sid
                and t["from_listing_sid"] == left.listing_sid
                and t["to_listing_sid"] == right.listing_sid
                and t["effective_from"] == right.effective_from
                for t in listing_transitions
            ):
                raise ValueError("historical_continuation_listing_ambiguous")
        listings[sid] = rows[-1].listing_sid
    new_members = set(admissions) - listings.keys()
    pending_admission = set()
    for sid in new_members:
        observed = [
            s
            for s in getattr(new, "asset_states", ())
            if s.security_sid == sid
            and s.has_usable_market_data
            and s.is_tradable
            and (s.effective_from is None or s.effective_from <= new.coverage_end)
            and (s.effective_to is None or new.coverage_end < s.effective_to)
        ]
        if not observed:
            pending_admission.add(sid)
            continue
        if len({s.listing_sid for s in observed}) != 1:
            raise ValueError("historical_continuation_new_listing_requires_admission")
        listings[sid] = observed[0].listing_sid
    new_members -= pending_admission
    admissions = {sid: day for sid, day in admissions.items() if sid not in pending_admission}
    states = extend_historical_states(
        old.asset_states,
        memberships,
        listings,
        cutoff=old.coverage_end,
        target=new.coverage_end,
        admissions=admissions,
    )
    if new_members:
        from dataclasses import replace

        dated = []
        for state in states:
            if state.security_sid not in new_members or state.effective_from >= new.coverage_end:
                dated.append(state)
                continue
            # Today's explicit production status does not establish tradability
            # on missed historical days. Prices are independently checked below.
            stop = min(state.effective_to, new.coverage_end)
            dated.append(
                replace(
                    state,
                    effective_to=stop,
                    is_tradable=False,
                    reason_codes=tuple(
                        sorted(set(state.reason_codes) | {"trading_status_not_observed"})
                    ),
                )
            )
            if state.effective_to > new.coverage_end:
                dated.append(replace(state, effective_from=new.coverage_end))
        states = tuple(dated)
    # Do not re-enable a previously quarantined/delisted asset on re-entry.
    for sid in set(admissions) - new_members:
        previous = max(
            (s for s in old.asset_states if s.security_sid == sid), key=lambda s: s.effective_from
        )
        if not previous.is_tradable or not previous.has_usable_market_data:
            raise ValueError("historical_continuation_readmission_requires_status_review")
    unavailable = set(
        (prior_disclosure or {})
        .get("membership_rebase", {})
        .get("members_without_admitted_state", ())
    )
    unavailable.update(map(str, pending_admission))
    for session in (
        XNYSCalendarGenerator()
        .generate(old.coverage_end + timedelta(days=1), new.coverage_end)
        .sessions
    ):
        actual = {
            s.security_sid
            for s in states
            if s.is_member and s.effective_from <= session.session_date < s.effective_to
        }
        expected = set(reference.members(session.session_date))
        if actual - expected or not set(map(str, expected - actual)) <= unavailable:
            raise ValueError("historical_continuation_member_states_require_rebuild")
    return dict(
        states=states,
        sessions=[
            s.session_date
            for s in XNYSCalendarGenerator()
            .generate(old.coverage_end + timedelta(days=1), new.coverage_end)
            .sessions
        ],
        membership=SimpleNamespace(
            membership_revision_id=reference.membership_revision_id,
            universe_definition_id=reference.universe_id,
        ),
        policy="reviewed_dated_membership_replay_v1",
        disclosure={
            **(prior_disclosure or {}),
            "membership_rebase": {
                **(prior_disclosure or {}).get("membership_rebase", {}),
                "members_without_admitted_state": sorted(unavailable),
            },
            "pending_member_admissions": [
                dict(
                    security_sid=str(sid),
                    excluded_from=str(
                        max(
                            old.coverage_end + timedelta(days=1),
                            min(a for a, _ in memberships[sid]),
                        )
                    ),
                    reason="independent_listing_status_price_admission_pending",
                )
                for sid in sorted(pending_admission, key=str)
            ],
            "new_member_admissions": [
                dict(
                    security_sid=str(s),
                    listing_sid=str(listings[s]),
                    membership_from=str(admissions[s]),
                    trading_status_observed_on=str(new.coverage_end),
                )
                for s in sorted(new_members, key=str)
            ],
            "reviewed_membership_revision": str(reference.membership_revision_id),
            "membership_knowledge_cutoff": str(reference.knowledge_cutoff_at),
            "provider_pit_claim": False,
        },
    )


def maintain_asset_continuation(engine, data_root, old, new, continuation):
    """Maintain exit holdings on the same asset heads before publishing membership."""
    from pathlib import Path

    from style_rotation.data.asset_adoption import adopt_market_revision
    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
    from style_rotation.data.market_correction import publish_correction
    from style_rotation.data.unified import UnifiedAssetData

    assets = UnifiedAssetData(engine, Path(data_root), historical_assembly=True)
    from dataclasses import replace

    from style_rotation.data.listing_identity import listing_aliases

    aliases = listing_aliases(engine)
    from style_rotation.data.listing_identity import canonical_states

    continuation["states"] = canonical_states(engine, continuation["states"])
    grouped = {}
    for state in continuation["states"]:
        if state.effective_from <= new.coverage_end and state.effective_to > old.coverage_end:
            listing = aliases.get(state.listing_sid, state.listing_sid)
            grouped.setdefault(listing, []).append(replace(state, listing_sid=listing))
    updated = 0
    for listing, states in grouped.items():
        reference = assets.reference(listing, "market_daily_bar")
        frame = assets.read(reference)
        audit = audit_state_price_coverage(
            states, frame, continuation["sessions"], cutoff=old.coverage_end
        )
        if not audit["missing"]:
            continue
        # Ordinary admitted current members already have these rows. This path
        # preserves the existing raw-first acquisition for exited but held assets.
        fresh, raw_input = automatic_holding_prices(
            engine,
            reference.security_sid,
            old.coverage_end - timedelta(days=20),
            new.coverage_end,
            DockerVolumeBlobStore(),
        )
        sources = set(fresh.listing_sid.astype(str))
        if len(sources) != 1:
            raise ValueError("holding_source_listing_ambiguous")
        source_listing = next(iter(sources))
        with engine.connect() as c:
            source_security = c.scalar(
                text("SELECT security_sid FROM catalog.listing WHERE listing_sid=:id"),
                dict(id=source_listing),
            )
        if source_security != reference.security_sid:
            raise ValueError("holding_source_security_differs")
        combined = append_verified_listing(
            frame,
            fresh,
            security_by_listing={
                str(listing): str(reference.security_sid),
                source_listing: str(source_security),
            },
            source=source_listing,
            target=str(listing),
        )
        combined = build_total_return_panel(
            combined.set_index(["listing_sid", "session_date"]).sort_index()
        ).reset_index()
        audit = audit_state_price_coverage(
            states, combined, continuation["sessions"], cutoff=old.coverage_end
        )
        if audit["missing"]:
            raise ValueError("automatic_historical_valuation_not_current")
        with engine.connect() as c:
            source = dict(
                c.execute(
                    text("SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:r"),
                    dict(r=reference.dataset_revision_id),
                )
                .mappings()
                .one()
            )
        source["knowledge_cutoff_at"] = datetime.now(UTC)
        revision = publish_correction(
            assets,
            combined,
            reference,
            source,
            ["automatic_holding_tail", raw_input.input_fingerprint],
            policy="canonical_asset_history.v1",
            extra_inputs=(raw_input,),
        )
        adopt_market_revision(engine, Path(data_root), revision)
        updated += 1
    return dict(holding_assets_checked=len(grouped), holding_assets_updated=updated)
