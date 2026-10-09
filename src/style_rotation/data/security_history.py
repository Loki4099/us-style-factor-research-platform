"""Evidence-pinned security histories across reviewed duplicate imported identities.

This is retrospective reconstruction: provider back-history under a new ticker is
accepted only with reviewed identity evidence and matching overlapping prices.
"""

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.historical_prices import append_verified_listing
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.unified import AssetDataReference
from style_rotation.data.security_distribution import SecurityDistribution, pin_distributions


@dataclass(frozen=True)
class IdentityEvidence:
    alias_sid: UUID
    canonical_sid: UUID
    effective_from: date
    known_at: datetime
    snapshot_id: UUID
    content_hash: str


@dataclass(frozen=True)
class ListingTransitionEvidence:
    from_listing_sid: UUID
    to_listing_sid: UUID
    effective_from: date
    known_at: datetime
    snapshot_id: UUID
    content_hash: str


@dataclass(frozen=True)
class SecurityHistoryReference:
    security_sid: UUID
    as_of: date
    knowledge_cutoff: datetime
    parts: tuple[AssetDataReference, ...]
    identities: tuple[IdentityEvidence, ...]
    listing_transitions: tuple[ListingTransitionEvidence, ...] = ()
    distributions: tuple[SecurityDistribution, ...] = ()

    @property
    def fingerprint(self):
        return sha256_hexdigest(self)


def pin_security_history(service, security_sid, *, as_of, known_at):
    security_sid = UUID(str(security_sid))
    with (
        service.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c,
        c.begin(),
    ):
        links = list(
            c.execute(
                text("""
            SELECT i.*,s.content_hash FROM catalog.security_identity_resolution i
            JOIN data.source_snapshot s ON s.snapshot_id=i.source_snapshot_id
            WHERE canonical_security_sid=:sid AND i.known_at<=:known
            AND effective_from<=:day AND (effective_to IS NULL OR :day<effective_to)
            ORDER BY alias_security_sid
        """),
                dict(sid=security_sid, known=known_at, day=as_of),
            ).mappings()
        )
        distribution_map = pin_distributions(c, [security_sid], known_at=known_at, through=as_of)
        sids = {security_sid} | {r["alias_security_sid"] for r in links}
        rows = []
        transitions = []
        for sid in sorted(sids, key=str):
            native = list(
                c.execute(
                    text("""
                SELECT l.security_sid,l.listing_sid,l.market_key,l.currency,l.venue_mic,
                       h.dimension_key,h.dataset_revision_id,
                       r.revision_fingerprint,r.knowledge_cutoff_at
                FROM catalog.listing l JOIN data.asset_dimension_head h USING(listing_sid)
                JOIN data.dataset_revision r USING(dataset_revision_id)
                WHERE l.security_sid=:sid AND h.dimension_key='market_daily_bar'
                  AND COALESCE((SELECT min(t.effective_from) FROM catalog.listing_transition t
                    WHERE t.to_listing_sid=l.listing_sid AND t.known_at<=:known),
                    l.valid_from)<=:day
            """),
                    dict(sid=sid, day=as_of, known=known_at),
                ).mappings()
            )
            markets = {(r["market_key"], r["currency"]) for r in native}
            venues = {r["venue_mic"] for r in native if r["venue_mic"] != "UNRESOLVED"}
            if len(markets) > 1:
                raise ValueError("security_has_multiple_listings_select_listing_explicitly")
            if len(venues) > 1:
                transfers = list(
                    c.execute(
                        text(
                            "SELECT t.*,s.content_hash FROM catalog.listing_transition t "
                            "JOIN data.source_snapshot s ON s.snapshot_id=t.source_snapshot_id "
                            "WHERE security_sid=:sid AND t.known_at<=:known "
                            "AND effective_from<=:day ORDER BY effective_from"
                        ),
                        dict(sid=sid, known=known_at, day=as_of),
                    ).mappings()
                )
                listings = {r["listing_sid"] for r in native}
                reviewed = set()
                for t in transfers:
                    if {t["from_listing_sid"], t["to_listing_sid"]} <= listings:
                        reviewed.update((t["from_listing_sid"], t["to_listing_sid"]))
                        transitions.append(
                            ListingTransitionEvidence(
                                t["from_listing_sid"],
                                t["to_listing_sid"],
                                t["effective_from"],
                                t["known_at"],
                                t["source_snapshot_id"],
                                t["content_hash"],
                            )
                        )
                if reviewed != listings:
                    raise ValueError("security_has_multiple_listings_select_listing_explicitly")
            rows.extend(
                {k: v for k, v in r.items() if k not in {"market_key", "currency", "venue_mic"}}
                for r in native
            )
    if not rows:
        raise LookupError("security_history_missing")
    if any(r["knowledge_cutoff_at"] > known_at for r in rows):
        raise ValueError("asset_head_newer_than_knowledge_cutoff")
    parts = tuple(
        service.reference(
            r["listing_sid"], r["dimension_key"], revision_id=r["dataset_revision_id"]
        )
        for r in sorted(rows, key=lambda r: str(r["listing_sid"]))
    )
    if any(h.knowledge_cutoff_at > known_at for p in parts for h in p.history):
        raise ValueError("asset_history_newer_than_knowledge_cutoff")
    identities = tuple(
        IdentityEvidence(
            r["alias_security_sid"],
            r["canonical_security_sid"],
            r["effective_from"],
            r["known_at"],
            r["source_snapshot_id"],
            r["content_hash"],
        )
        for r in links
    )
    return SecurityHistoryReference(
        security_sid, as_of, known_at, parts, identities, tuple(transitions),
        distribution_map.get(security_sid, ())
    )


def combine_security_history(reference, frames):
    if len(frames) != len(reference.parts) or not frames:
        raise ValueError("security_history_parts_missing")
    aliases = {
        i.alias_sid
        for i in reference.identities
        if i.canonical_sid == reference.security_sid
        and i.effective_from <= reference.as_of
        and i.known_at <= reference.knowledge_cutoff
    }
    prepared = []
    for part, frame in zip(reference.parts, frames, strict=True):
        if part.security_sid != reference.security_sid and part.security_sid not in aliases:
            raise ValueError("unreviewed_security_identity")
        if part.knowledge_cutoff_at > reference.knowledge_cutoff:
            raise ValueError("asset_head_newer_than_knowledge_cutoff")
        frame = frame.copy()
        if set(frame.security_sid.astype(str)) != {str(part.security_sid)} or set(
            frame.listing_sid.astype(str)
        ) != {str(part.listing_sid)}:
            raise ValueError("security_history_part_identity_differs")
        frame["session_date"] = pd.to_datetime(frame.session_date)
        frame = frame.loc[frame.session_date.dt.date <= reference.as_of].copy()
        if frame.empty:
            raise ValueError("security_history_no_rows_before_as_of")
        frame["source_security_sid"] = frame.security_sid.astype(str)
        frame["source_listing_sid"] = frame.listing_sid.astype(str)
        if "source_dataset_revision_id" not in frame:
            frame["source_dataset_revision_id"] = str(part.dataset_revision_id)
        prepared.append((part, frame))
    prepared.sort(key=lambda p: (p[1].session_date.min(), str(p[0].listing_sid)))
    first, history = prepared[0]
    original = history.copy()
    target = str(first.listing_sid)
    security_map = {str(p.listing_sid): str(reference.security_sid) for p, _ in prepared}
    for part, frame in prepared[1:]:
        history = append_verified_listing(
            history,
            frame,
            security_by_listing=security_map,
            source=str(part.listing_sid),
            target=target,
            transition=next(
                (
                    t
                    for t in reference.listing_transitions
                    if t.to_listing_sid == part.listing_sid
                    and t.known_at <= reference.knowledge_cutoff
                ),
                None,
            ),
        )
    history["security_sid"] = str(reference.security_sid)
    if len(prepared) > 1:
        history = build_total_return_panel(
            history.set_index(["listing_sid", "session_date"]).sort_index()
        ).reset_index()
        check = original[["session_date", "close_adj"]].merge(
            history[["session_date", "close_adj"]], on="session_date", suffixes=("_old", "_new")
        )
        if len(check) != len(original) or not np.allclose(
            check.close_adj_old, check.close_adj_new, rtol=1e-7, atol=1e-8
        ):
            raise ValueError("security_history_changed_prior_returns")
    history["trading_listing_sid"] = history.listing_sid.astype(str)
    if reference.listing_transitions:
        transfers = sorted(reference.listing_transitions, key=lambda t: t.effective_from)
        for transfer in transfers:
            if transfer.known_at > reference.knowledge_cutoff:
                raise ValueError("listing_transition_not_known")
        history["trading_listing_sid"] = str(transfers[0].from_listing_sid)
        for transfer in transfers:
            history.loc[
                history.session_date.dt.date >= transfer.effective_from, "trading_listing_sid"
            ] = str(transfer.to_listing_sid)
    return history.sort_values("session_date").reset_index(drop=True)


def read_security_history(service, reference):
    # Each Dataset reader verifies source files/fingerprints; the frozen reference
    # carries identity evidence and never silently resolves newer heads.
    return combine_security_history(reference, [service.read(p) for p in reference.parts])


def pin_security_histories(service, security_sids, *, as_of, known_at, _collect_errors=None):
    """Pin requested price/identity histories in one repeatable-read transaction.

    Absence is explicit None; ambiguity, cycles and future evidence still fail.
    Single-reference legacy entry remains available for replay/parity checks.
    """
    from collections import defaultdict

    from style_rotation.data.unified import AssetHistoryPart

    ids = tuple(sorted({UUID(str(s)) for s in security_sids}, key=str))
    if not ids:
        return {}
    with (
        service.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c,
        c.begin(),
    ):
        links = list(
            c.execute(
                text("""
            SELECT i.*,s.content_hash FROM catalog.security_identity_resolution i
            JOIN data.source_snapshot s ON s.snapshot_id=i.source_snapshot_id
            WHERE canonical_security_sid=ANY(CAST(:ids AS uuid[])) AND i.known_at<=:known
              AND effective_from<=:day AND (effective_to IS NULL OR :day<effective_to)
            ORDER BY canonical_security_sid,alias_security_sid
        """),
                dict(ids=list(ids), known=known_at, day=as_of),
            ).mappings()
        )
        distribution_map = pin_distributions(c, ids, known_at=known_at, through=as_of)
        all_ids = sorted(set(ids) | {r["alias_security_sid"] for r in links}, key=str)
        native = list(
            c.execute(
                text("""
            SELECT l.security_sid,l.listing_sid,l.market_key,l.currency,l.venue_mic,
                   h.dimension_key,h.dataset_revision_id,r.revision_fingerprint,r.knowledge_cutoff_at
            FROM catalog.listing l JOIN data.asset_dimension_head h USING(listing_sid)
            JOIN data.dataset_revision r USING(dataset_revision_id)
            WHERE l.security_sid=ANY(CAST(:ids AS uuid[])) AND h.dimension_key='market_daily_bar'
              AND COALESCE((SELECT min(t.effective_from) FROM catalog.listing_transition t
                    WHERE t.to_listing_sid=l.listing_sid AND t.known_at<=:known),
                    l.valid_from)<=:day
            ORDER BY l.security_sid,l.listing_sid
        """),
                dict(ids=all_ids, day=as_of, known=known_at),
            ).mappings()
        )
        transfers = list(
            c.execute(
                text("""
            SELECT t.*,s.content_hash FROM catalog.listing_transition t
            JOIN data.source_snapshot s ON s.snapshot_id=t.source_snapshot_id
            WHERE security_sid=ANY(CAST(:ids AS uuid[])) AND t.known_at<=:known
              AND effective_from<=:day ORDER BY security_sid,effective_from
        """),
                dict(ids=all_ids, known=known_at, day=as_of),
            ).mappings()
        )
        history = list(
            c.execute(
                text("""
            WITH RECURSIVE chain(listing_sid,dataset_revision_id) AS (
                SELECT listing_sid,dataset_revision_id FROM data.asset_dimension_head
                WHERE listing_sid=ANY(CAST(:ids AS uuid[])) AND dimension_key='market_daily_bar'
                UNION
                SELECT h.listing_sid,h.parent_dataset_revision_id
                FROM chain p JOIN data.asset_history_link h
                  ON h.listing_sid=p.listing_sid AND h.dataset_revision_id=p.dataset_revision_id
                 AND h.dimension_key='market_daily_bar'
                WHERE h.parent_dataset_revision_id IS NOT NULL
            )
            SELECT c.listing_sid,c.dataset_revision_id,r.revision_fingerprint,r.knowledge_cutoff_at,
                   h.parent_dataset_revision_id
            FROM chain c JOIN data.dataset_revision r USING(dataset_revision_id)
            LEFT JOIN data.asset_history_link h ON h.listing_sid=c.listing_sid
              AND h.dataset_revision_id=c.dataset_revision_id AND h.dimension_key='market_daily_bar'
        """),
                dict(ids=[r["listing_sid"] for r in native]),
            ).mappings()
        )
    native_by, links_by, transfers_by = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in native:
        native_by[r["security_sid"]].append(r)
    for r in links:
        links_by[r["canonical_security_sid"]].append(r)
    for r in transfers:
        transfers_by[r["security_sid"]].append(r)
    history_by = {(r["listing_sid"], r["dataset_revision_id"]): r for r in history}
    result = {}
    for sid in ids:
        try:
            own_links = links_by[sid]
            rows = []
            transitions = []
            for linked in sorted({sid} | {r["alias_security_sid"] for r in own_links}, key=str):
                own = native_by[linked]
                if len({(r["market_key"], r["currency"]) for r in own}) > 1:
                    raise ValueError("security_has_multiple_listings_select_listing_explicitly")
                if len({r["venue_mic"] for r in own if r["venue_mic"] != "UNRESOLVED"}) > 1:
                    listings = {r["listing_sid"] for r in own}
                    reviewed = set()
                    for t in transfers_by[linked]:
                        if {t["from_listing_sid"], t["to_listing_sid"]} <= listings:
                            reviewed.update((t["from_listing_sid"], t["to_listing_sid"]))
                            transitions.append(
                                ListingTransitionEvidence(
                                    t["from_listing_sid"],
                                    t["to_listing_sid"],
                                    t["effective_from"],
                                    t["known_at"],
                                    t["source_snapshot_id"],
                                    t["content_hash"],
                                )
                            )
                    if reviewed != listings:
                        raise ValueError("security_has_multiple_listings_select_listing_explicitly")
                rows.extend(own)
            if not rows:
                result[sid] = None
                continue
            parts = []
            for row in sorted(rows, key=lambda r: str(r["listing_sid"])):
                lid, rid = row["listing_sid"], row["dataset_revision_id"]
                if row["knowledge_cutoff_at"] > known_at:
                    raise ValueError("asset_head_newer_than_knowledge_cutoff")
                parent = history_by[(lid, rid)]["parent_dataset_revision_id"]
                seen = {rid}
                chain = []
                while parent is not None:
                    if parent in seen:
                        raise ValueError("asset_history_cycle")
                    seen.add(parent)
                    h = history_by[(lid, parent)]
                    if h["knowledge_cutoff_at"] > known_at:
                        raise ValueError("asset_history_newer_than_knowledge_cutoff")
                    chain.append(
                        AssetHistoryPart(
                            parent, h["revision_fingerprint"], h["knowledge_cutoff_at"]
                        )
                    )
                    parent = h["parent_dataset_revision_id"]
                parts.append(
                    AssetDataReference(
                        security_sid=row["security_sid"],
                        listing_sid=lid,
                        dimension_key=row["dimension_key"],
                        dataset_revision_id=rid,
                        revision_fingerprint=row["revision_fingerprint"],
                        knowledge_cutoff_at=row["knowledge_cutoff_at"],
                        history=tuple(reversed(chain)),
                    )
                )
            identities = tuple(
                IdentityEvidence(
                    r["alias_security_sid"],
                    r["canonical_security_sid"],
                    r["effective_from"],
                    r["known_at"],
                    r["source_snapshot_id"],
                    r["content_hash"],
                )
                for r in own_links
            )
            result[sid] = SecurityHistoryReference(
                sid, as_of, known_at, tuple(parts), identities, tuple(transitions),
                distribution_map.get(sid, ())
            )
        except ValueError as error:
            if _collect_errors is None:
                raise
            _collect_errors[(sid, as_of)] = str(error)
            result[sid] = None
    return result
