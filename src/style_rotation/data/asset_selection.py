"""Select assets from dated membership and the asset master, never legacy eligibility."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import text

from style_rotation.data.membership_history import InvestmentTimeline


@dataclass(frozen=True)
class ListingIdentity:
    listing_sid: UUID
    market_key: str
    venue_mic: str
    currency: str
    calendar_key: str
    valid_from: date | None
    valid_to: date | None


@dataclass(frozen=True)
class AssetIdentity:
    security_sid: UUID
    security_key: str | None
    name: str | None
    instrument_family: str | None
    listings: tuple[ListingIdentity, ...] = ()


@dataclass(frozen=True)
class ResolvedAssetSelection:
    timeline: InvestmentTimeline
    identities: tuple[AssetIdentity, ...]

    def __post_init__(self):
        ids = tuple(i.security_sid for i in self.identities)
        if ids != tuple(sorted(set(self.timeline.security_sids), key=str)):
            raise ValueError("asset_selection_master_scope_differs")

    @property
    def missing_master(self):
        return tuple(i.security_sid for i in self.identities if i.security_key is None)

    @property
    def missing_listing(self):
        return tuple(i.security_sid for i in self.identities if not i.listings)


def read_asset_identities(engine, security_sids):
    """Keep absent identities/listings explicit, including inactive historical members.

    This is descriptive catalog metadata. Listing ranges and master status are not
    trading permission and are not independently verified price availability.
    """
    ids = tuple(sorted(set(security_sids), key=str))
    if not ids:
        return ()
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        masters = {
            r["security_sid"]: r
            for r in c.execute(
                text(
                    "SELECT security_sid,security_key,name,instrument_family FROM catalog.security "
                    "WHERE security_sid=ANY(:ids)"
                ),
                dict(ids=list(ids)),
            ).mappings()
        }
        listings = {}
        for row in c.execute(
            text(
                "SELECT security_sid,listing_sid,market_key,venue_mic,currency,calendar_key,"
                "valid_from,valid_to FROM catalog.listing WHERE security_sid=ANY(:ids) "
                "ORDER BY security_sid,listing_sid"
            ),
            dict(ids=list(ids)),
        ).mappings():
            values = dict(row)
            sid = values.pop("security_sid")
            listings.setdefault(sid, []).append(ListingIdentity(**values))
    return tuple(
        AssetIdentity(
            sid,
            masters.get(sid, {}).get("security_key"),
            masters.get(sid, {}).get("name"),
            masters.get(sid, {}).get("instrument_family"),
            tuple(listings.get(sid, ())),
        )
        for sid in ids
    )


def resolve_asset_selection(assets, scope, *, start, end, membership_reference=None):
    timeline = scope.timeline(
        assets, start=start, end=end, membership_reference=membership_reference
    )
    identities = assets.asset_identities(timeline.security_sids)
    return ResolvedAssetSelection(timeline, identities)


class LegacySelectionMismatch(ValueError):
    """The full selection is preserved while the remaining legacy consumer rejects it."""

    def __init__(self, selection, legacy_sids):
        self.selection = selection
        expected = set(selection.timeline.security_sids)
        self.missing_from_legacy = tuple(sorted(expected - set(legacy_sids), key=str))
        self.extra_in_legacy = tuple(sorted(set(legacy_sids) - expected, key=str))
        super().__init__(
            "unified_catalog_selection_scope_differs:"
            f"expected={len(expected)}:missing_from_legacy={len(self.missing_from_legacy)}:"
            f"extra_in_legacy={len(self.extra_in_legacy)}:"
            f"missing_master={len(selection.missing_master)}:"
            f"missing_listing={len(selection.missing_listing)}"
        )
