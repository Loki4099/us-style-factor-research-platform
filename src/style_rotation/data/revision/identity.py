from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from datetime import date

from sqlalchemy import text
from sqlalchemy.engine import Connection


def resolve_active_listing_sids(
    connection: Connection,
    *,
    security_sids: Iterable[uuid.UUID],
    as_of: date,
) -> dict[uuid.UUID, uuid.UUID]:
    """Resolve each Security SID to exactly one active Listing SID.

    The legacy Asset hop is deliberately kept inside this Catalog adapter.  Neither
    the returned mapping nor a Dataset Revision exposes that compatibility identity.
    """

    requested = _unique_uuid_tuple(security_sids, label="Security SID")
    if not requested:
        return {}
    rows = connection.execute(
        text(
            "SELECT security.security_id AS security_sid,"
            "listing.asset_listing_id AS listing_sid FROM catalog.security security "
            "LEFT JOIN catalog.asset_listing listing ON "
            "listing.asset_id=security.legacy_asset_id AND "
            "(listing.valid_from IS NULL OR listing.valid_from<=:as_of) AND "
            "(listing.valid_to IS NULL OR :as_of<listing.valid_to) WHERE "
            "security.security_id=ANY(CAST(:security_sids AS uuid[])) ORDER BY "
            "security.security_id,listing.asset_listing_id"
        ),
        {"security_sids": list(requested), "as_of": as_of},
    ).mappings()
    return unique_active_listing_sids(requested_security_sids=requested, rows=rows)


def unique_active_listing_sids(
    *,
    requested_security_sids: Iterable[uuid.UUID],
    rows: Iterable[Mapping[str, object]],
) -> dict[uuid.UUID, uuid.UUID]:
    """Validate a Catalog result without guessing through missing or multiple Listings."""

    requested = _unique_uuid_tuple(requested_security_sids, label="Security SID")
    requested_set = set(requested)
    candidates: dict[uuid.UUID, set[uuid.UUID]] = {sid: set() for sid in requested}
    observed_securities: set[uuid.UUID] = set()
    for row in rows:
        security_sid = _uuid(row.get("security_sid"), label="Security SID")
        if security_sid not in requested_set:
            raise ValueError(f"Catalog returned an unrequested Security SID: {security_sid}")
        observed_securities.add(security_sid)
        listing_value = row.get("listing_sid")
        if listing_value is not None:
            candidates[security_sid].add(_uuid(listing_value, label="Listing SID"))

    missing_security = sorted(str(item) for item in requested_set - observed_securities)
    if missing_security:
        raise LookupError(f"Catalog is missing Security SIDs: {missing_security}")
    unresolved = sorted(str(item) for item, values in candidates.items() if not values)
    if unresolved:
        raise LookupError(f"Catalog has no active Listing SID for Security SIDs: {unresolved}")
    ambiguous = {
        str(item): tuple(sorted(str(value) for value in values))
        for item, values in candidates.items()
        if len(values) != 1
    }
    if ambiguous:
        raise ValueError(f"Catalog has multiple active Listing SIDs: {ambiguous}")
    return {security: next(iter(values)) for security, values in candidates.items()}


def resolve_relational_asset_ids(
    connection: Connection, *, listing_sids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """Resolve Listing SIDs only at the compatibility SQL materialization boundary."""

    requested = _unique_uuid_tuple(listing_sids, label="Listing SID")
    if not requested:
        return {}
    rows = connection.execute(
        text(
            "SELECT asset_listing_id AS listing_sid,asset_id AS relational_asset_id "
            "FROM catalog.asset_listing WHERE "
            "asset_listing_id=ANY(CAST(:listing_sids AS uuid[]))"
        ),
        {"listing_sids": list(requested)},
    ).mappings()
    result: dict[uuid.UUID, uuid.UUID] = {}
    for row in rows:
        listing_sid = _uuid(row.get("listing_sid"), label="Listing SID")
        relational_asset_id = _uuid(row.get("relational_asset_id"), label="relational Asset ID")
        if listing_sid in result:
            raise ValueError(f"Catalog returned duplicate Listing SID: {listing_sid}")
        result[listing_sid] = relational_asset_id
    missing = sorted(str(item) for item in set(requested) - set(result))
    if missing:
        raise LookupError(f"Catalog is missing relational projection for Listing SIDs: {missing}")
    return result


def _unique_uuid_tuple(values: Iterable[uuid.UUID], *, label: str) -> tuple[uuid.UUID, ...]:
    result = tuple(_uuid(value, label=label) for value in values)
    if len(set(result)) != len(result):
        raise ValueError(f"{label} input must be unique")
    return tuple(sorted(result, key=str))


def _uuid(value: object, *, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{label} must be a UUID") from error
