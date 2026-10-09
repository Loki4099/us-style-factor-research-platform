"""Current manual selection is separate from the complete historical member timeline."""

from contextvars import ContextVar
from datetime import date

from style_rotation.data.asset_pool import (
    AssetPoolSelectableAsset,
    AssetPoolSelectableCatalog,
    _display_symbol,
)
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES, membership_universe

DURABLE_MANUAL_SCOPE = ContextVar("durable_manual_scope", default=frozenset())
DURABLE_TERMINAL_DATE = ContextVar("durable_terminal_date", default=None)


def pool_asset_identities(assets, pool):
    if pool.membership_mode in DATED_MEMBERSHIP_MODES:
        reference = assets.membership_reference(membership_universe(assets, pool))
        ids = {
            i.security_sid
            for i in reference.timeline(start=reference.coverage_start, end=reference.coverage_end)
        }
    else:
        ids = {s.security_sid for s in pool.asset_states}
    return assets.asset_identities(tuple(sorted(ids, key=str)))


def currently_selectable(assets, sid, day):
    try:
        reference = assets.status_reference(sid)
    except LookupError as error:
        if error.args != ("asset_status_head_missing",):
            raise
        return False
    state = next(
        (i for i in reversed(reference.intervals) if i.effective_from <= day < i.effective_to), None
    )
    return bool(state and state.data_admitted and state.is_tradable and not state.quarantined)


def current_listings(identity, day):
    return tuple(
        entry
        for entry in identity.listings
        if entry.venue_mic != "UNRESOLVED"
        and (entry.valid_from is None or entry.valid_from <= day)
        and (entry.valid_to is None or day < entry.valid_to)
    )


def require_current_manual_investment(assets, ids, day):
    unavailable = [str(s) for s in ids if not currently_selectable(assets, s, day)]
    if unavailable:
        raise ValueError("manual_investment_not_currently_selectable:" + ",".join(unavailable))
    identities = assets.asset_identities(tuple(sorted(ids, key=str)))
    if {i.security_sid for i in identities} != set(ids) or any(
        len(current_listings(i, day)) != 1 for i in identities
    ):
        raise ValueError("manual_investment_current_listing_unavailable")


def current_selection_day(pool, *, now=None):
    """Use the market's last due session, never an old data package's endpoint."""
    from style_rotation.runtime.continuous import expected_session

    markets = {s.market_key for s in pool.asset_states}
    if len(markets) != 1:
        raise ValueError("manual_selection_market_ambiguous")
    return expected_session(next(iter(markets)), now=now)


def selectable_catalog(assets, pool, *, as_of=None):
    day = as_of or current_selection_day(pool)
    items = []
    for identity in pool_asset_identities(assets, pool):
        if not identity.security_key or not identity.instrument_family or not identity.listings:
            continue  # Retained in historical membership, never invented as a selectable listing.
        current = current_listings(identity, day)
        listing = max(
            current or identity.listings,
            key=lambda entry: (entry.valid_from or date.min, str(entry.listing_sid)),
        )
        starts = [entry.valid_from for entry in identity.listings if entry.valid_from is not None]
        ends = [entry.valid_to for entry in identity.listings if entry.valid_to is not None]
        items.append(
            AssetPoolSelectableAsset(
                security_sid=identity.security_sid,
                security_key=identity.security_key,
                symbol=_display_symbol(identity.security_key, market_key=listing.market_key),
                name=identity.name or identity.security_key,
                market_key=listing.market_key,
                instrument_family=identity.instrument_family,
                venue_mic=listing.venue_mic,
                currency=listing.currency,
                calendar_key=listing.calendar_key,
                available_from=min(starts) if starts else None,
                available_to=max(ends) if len(ends) == len(identity.listings) else None,
                interval_count=len(identity.listings),
                currently_available=bool(
                    len(current) == 1 and currently_selectable(assets, identity.security_sid, day)
                ),
            )
        )
    return AssetPoolSelectableCatalog(
        pool.asset_pool_revision_id,
        pool.activation_channel,
        pool.release_fingerprint,
        tuple(sorted(items, key=lambda i: (i.symbol.casefold(), str(i.security_sid)))),
    )
