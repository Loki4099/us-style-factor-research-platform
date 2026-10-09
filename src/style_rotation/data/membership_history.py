"""Immutable dated membership inputs, independent of prices and consumer purpose."""

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.member_repair import canonical_security


@dataclass(frozen=True)
class MemberInterval:
    security_sid: UUID
    effective_from: date
    effective_to: date | None = None

    def __post_init__(self):
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("membership_interval_empty_or_reversed")


@dataclass(frozen=True)
class MemberIdentity:
    alias_security_sid: UUID
    canonical_security_sid: UUID
    effective_from: date
    effective_to: date | None
    known_at: datetime
    source_snapshot_id: UUID
    content_hash: str


@dataclass(frozen=True)
class MembershipReference:
    universe_id: UUID
    membership_revision_id: UUID
    content_fingerprint: str
    coverage_start: date
    coverage_end: date
    knowledge_cutoff_at: datetime
    intervals: tuple[MemberInterval, ...]
    identities: tuple[MemberIdentity, ...] = ()

    @property
    def fingerprint(self):
        return sha256_hexdigest(self)

    def timeline(self, *, start: date, end: date) -> tuple[MemberInterval, ...]:
        if start > end:
            raise ValueError("membership_window_reversed")
        if start < self.coverage_start or end > self.coverage_end:
            raise ValueError("membership_read_outside_evidence_window")
        stop = end + timedelta(days=1)
        links = [asdict(i) for i in self.identities]
        # Identity changes can split a member interval without adding/removing
        # an asset. Apply each link only on its evidenced effective dates.
        boundaries = {start, stop}
        for link in self.identities:
            if link.known_at > self.knowledge_cutoff_at:
                raise ValueError("membership_identity_newer_than_reference")
            boundaries.update(
                d
                for d in (link.effective_from, link.effective_to)
                if d is not None and start < d < stop
            )
        result = []
        for interval in self.intervals:
            begin, finish = (
                max(start, interval.effective_from),
                min(stop, interval.effective_to or stop),
            )
            if begin >= finish:
                continue
            cuts = sorted({begin, finish, *(d for d in boundaries if begin < d < finish)})
            for left, right in zip(cuts[:-1], cuts[1:], strict=True):
                sid = UUID(
                    canonical_security(
                        interval.security_sid, left, links, known_at=self.knowledge_cutoff_at
                    )
                )
                result.append(MemberInterval(sid, left, right))
        merged = []
        for item in sorted(result, key=lambda i: (str(i.security_sid), i.effective_from)):
            if merged and merged[-1].security_sid == item.security_sid:
                previous = merged[-1]
                if item.effective_from < previous.effective_to:
                    raise ValueError("overlapping_canonical_membership")
                if item.effective_from == previous.effective_to:
                    merged[-1] = MemberInterval(
                        item.security_sid, previous.effective_from, item.effective_to
                    )
                    continue
            merged.append(item)
        return tuple(merged)

    def members(self, as_of: date) -> tuple[UUID, ...]:
        return tuple(i.security_sid for i in self.timeline(start=as_of, end=as_of))


def pin_membership(engine, universe_id, *, revision_id=None):
    """Pin head, intervals and known identity evidence in one database snapshot."""
    universe_id = UUID(str(universe_id))
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        if revision_id is None:
            revision_id = c.scalar(
                text(
                    "SELECT membership_revision_id FROM data.universe_membership_head "
                    "WHERE universe_definition_id=:u"
                ),
                dict(u=universe_id),
            )
        if revision_id is None:
            raise LookupError("unified_membership_head_missing")
        revision = (
            c.execute(
                text(
                    "SELECT * FROM data.membership_revision WHERE membership_revision_id=:r "
                    "AND universe_definition_id=:u"
                ),
                dict(r=revision_id, u=universe_id),
            )
            .mappings()
            .one()
        )
        rows = (
            c.execute(
                text(
                    "SELECT security_sid,effective_from,effective_to "
                    "FROM data.universe_membership_interval "
                    "WHERE membership_revision_id=:r ORDER BY security_sid,effective_from"
                ),
                dict(r=revision_id),
            )
            .mappings()
            .all()
        )
        links = (
            c.execute(
                text(
                    "SELECT i.alias_security_sid,i.canonical_security_sid,"
                    "i.effective_from,i.effective_to,"
                    "i.known_at,i.source_snapshot_id,s.content_hash "
                    "FROM catalog.security_identity_resolution i "
                    "JOIN data.source_snapshot s ON s.snapshot_id=i.source_snapshot_id "
                    "WHERE i.known_at<=:known ORDER BY i.alias_security_sid,i.effective_from"
                ),
                dict(known=revision["knowledge_cutoff_at"]),
            )
            .mappings()
            .all()
        )
    return MembershipReference(
        universe_id,
        UUID(str(revision_id)),
        revision["content_fingerprint"],
        revision["coverage_start"],
        revision["coverage_end"],
        revision["knowledge_cutoff_at"],
        tuple(MemberInterval(**r) for r in rows),
        tuple(MemberIdentity(**r) for r in links),
    )


@dataclass(frozen=True)
class InvestmentTimeline:
    """A run-local selection; it is not a durable experiment record."""

    selection_fingerprint: str
    start: date
    end: date
    intervals: tuple[MemberInterval, ...]
    membership_reference: MembershipReference | None = None

    @property
    def fingerprint(self):
        return sha256_hexdigest(self)

    @property
    def security_sids(self):
        return tuple(sorted({i.security_sid for i in self.intervals}, key=str))

    def members(self, as_of):
        if not self.start <= as_of <= self.end:
            raise ValueError("investment_timeline_read_outside_window")
        return tuple(
            i.security_sid
            for i in self.intervals
            if i.effective_from <= as_of and (i.effective_to is None or as_of < i.effective_to)
        )
