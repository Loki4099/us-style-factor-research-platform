"""Pinned price availability and explicit trading-state evidence, independent of membership.

The legacy adapter is a conservative migration bridge, not a new market-status
feed. Unknown trading state is never inferred from the existence of a price.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.security_history import SecurityHistoryReference


@dataclass(frozen=True)
class AssetAvailability:
    security_sid: UUID
    source_fingerprint: str
    usable_sessions: tuple[date, ...]
    tradable_sessions: tuple[date, ...]

    def __post_init__(self):
        if len(self.source_fingerprint) != 64 or any(
            c not in "0123456789abcdef" for c in self.source_fingerprint
        ):
            raise ValueError("asset_availability_source_fingerprint_invalid")
        for days in (self.usable_sessions, self.tradable_sessions):
            if days != tuple(sorted(set(days))):
                raise ValueError("asset_availability_sessions_not_canonical")


@dataclass(frozen=True)
class AssetStatusInterval:
    effective_from: date
    effective_to: date
    data_admitted: bool
    has_usable_market_data: bool
    is_tradable: bool
    quarantined: bool
    observed_at: datetime | None
    reason_codes: tuple[str, ...]

    def __post_init__(self):
        if self.effective_from >= self.effective_to:
            raise ValueError("asset_status_interval_reversed")
        if self.observed_at is not None and self.observed_at.utcoffset() is None:
            raise ValueError("asset_status_observed_at_naive")


@dataclass(frozen=True)
class AssetStatusReference:
    security_sid: UUID
    source_kind: str
    source_revision_id: UUID
    source_fingerprint: str
    knowledge_cutoff: datetime
    intervals: tuple[AssetStatusInterval, ...]

    def __post_init__(self):
        if self.knowledge_cutoff.utcoffset() is None:
            raise ValueError("asset_status_knowledge_cutoff_naive")
        if (
            not self.source_kind
            or len(self.source_fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in self.source_fingerprint)
        ):
            raise ValueError("asset_status_source_invalid")
        previous = None
        for interval in self.intervals:
            if previous is not None and interval.effective_from < previous:
                raise ValueError("asset_status_intervals_overlap_or_unsorted")
            if interval.observed_at and interval.observed_at > self.knowledge_cutoff:
                raise ValueError("asset_status_observation_newer_than_source")
            previous = interval.effective_to


def legacy_status_reference(pool, security_sid):
    """Pin already admitted flags, NEVER the is_member/population_available flag.

    Do not extend a release's positive trading assertions beyond its coverage.
    All original blocks and their reasons remain explicit in this evidence.
    """
    intervals = []
    for state in pool.asset_states:
        if state.security_sid != security_sid:
            continue
        # Current eligibility was assessed for the publication's target session,
        # not every historical bar in its retention window.
        floor = pool.coverage_end if pool.profile == "production_current" else pool.coverage_start
        start = max(floor, state.effective_from or floor)
        stop = min(
            pool.coverage_end + timedelta(days=1),
            state.effective_to or pool.coverage_end + timedelta(days=1),
        )
        if start >= stop:
            continue
        intervals.append(
            AssetStatusInterval(
                start,
                stop,
                # Legacy production data_admitted also included is_member and
                # is_tradable. Keep those axes separate in the asset contract.
                state.has_usable_market_data
                if pool.profile == "production_current"
                else state.data_admitted,
                state.has_usable_market_data,
                state.is_tradable,
                "research_data_quarantine" in state.reason_codes
                or state.valuation_state == "research_quarantine_carry_last_legal_close",
                state.observed_at,
                tuple(sorted(state.reason_codes)),
            )
        )
    return AssetStatusReference(
        security_sid,
        "legacy_pool_state_bridge_v1",
        pool.asset_pool_revision_id,
        pool.release_fingerprint,
        pool.knowledge_cutoff_at,
        tuple(sorted(intervals, key=lambda i: i.effective_from)),
    )


@dataclass(frozen=True)
class AssetAvailabilityReference:
    security_sid: UUID
    price: SecurityHistoryReference | None
    status: AssetStatusReference | None

    def __post_init__(self):
        if any(
            r is not None and r.security_sid != self.security_sid for r in (self.price, self.status)
        ):
            raise ValueError("asset_availability_reference_identity_mismatch")

    @property
    def fingerprint(self):
        return sha256_hexdigest({"policy": "asset_availability_v1", "reference": self})


@dataclass(frozen=True)
class AssetAvailabilityRead:
    reference: AssetAvailabilityReference
    availability: AssetAvailability
    valid_price_sessions: tuple[date, ...]
    unknown_trading_sessions: tuple[date, ...]
    quarantined_sessions: tuple[date, ...]


def read_availability(assets, reference, *, sessions, _cache=True):
    """Read exact source revisions; no head lookup, forward fill or auto-unfreeze.

    Valid prices can warm factors before pool entry. Trading requires an explicit
    positive status. A quarantine remains in force across gaps/end of its source;
    only a subsequent explicit admitted usable non-quarantine state lifts it.
    This produces qualification, not permission to truncate holdings valuation.
    """
    if _cache and callable(getattr(assets, "availability_read", None)):
        return assets.availability_read(reference, sessions=sessions)
    if not sessions or sessions != tuple(sorted(set(sessions))):
        raise ValueError("asset_availability_sessions_not_canonical")
    prices = set()
    if reference.price is not None:
        if sessions[-1] > reference.price.as_of:
            raise ValueError("asset_availability_after_price_reference")
        window_reader = getattr(assets, "read_security_window", None)
        frame = (
            window_reader(reference.price, start=sessions[0], end=sessions[-1])
            if callable(window_reader)
            else assets.read_security(reference.price)
        )
        if set(frame.security_sid.astype(str)) - {str(reference.security_sid)}:
            raise ValueError("asset_availability_price_identity_mismatch")
        days = pd.to_datetime(frame.session_date, errors="raise").dt.date
        if days.isna().any() or days.duplicated().any():
            raise ValueError("asset_availability_price_dates_invalid")
        valid = pd.Series(True, index=frame.index)
        for name in ("close_adj", "close_as_traded"):
            values = pd.to_numeric(frame[name], errors="coerce")
            valid &= values.gt(0) & values.lt(float("inf"))
        prices = set(days[valid])
    intervals = reference.status.intervals if reference.status else ()
    usable, tradable, unknown, blocked = [], [], [], []
    index, quarantine = 0, False
    for day in sessions:
        # Consume ALL prior changes, including intervals between requested days.
        while index < len(intervals) and intervals[index].effective_from <= day:
            change = intervals[index]
            if change.quarantined:
                quarantine = True
            elif change.data_admitted and change.has_usable_market_data:
                quarantine = False
            index += 1
        state = intervals[index - 1] if index else None
        if state is not None and day >= state.effective_to:
            state = None
        if state is None:
            unknown.append(day)
        if quarantine:
            blocked.append(day)
        data_allowed = not quarantine and (
            state is None or (state.data_admitted and state.has_usable_market_data)
        )
        if day in prices and data_allowed:
            usable.append(day)
        # Missing our price is NOT evidence that the exchange stopped trading.
        if state and state.data_admitted and state.is_tradable and not quarantine:
            tradable.append(day)
    return AssetAvailabilityRead(
        reference,
        AssetAvailability(
            reference.security_sid, reference.fingerprint, tuple(usable), tuple(tradable)
        ),
        tuple(d for d in sessions if d in prices),
        tuple(unknown),
        tuple(blocked),
    )


def slice_availability(value, *, sessions):
    """Project a verified wider read; no new status or price inference."""
    from dataclasses import replace

    chosen = frozenset(sessions)

    def keep(days):
        return tuple(d for d in days if d in chosen)

    return replace(
        value,
        availability=replace(
            value.availability,
            usable_sessions=keep(value.availability.usable_sessions),
            tradable_sessions=keep(value.availability.tradable_sessions),
        ),
        valid_price_sessions=keep(value.valid_price_sessions),
        unknown_trading_sessions=keep(value.unknown_trading_sessions),
        quarantined_sessions=keep(value.quarantined_sessions),
    )
