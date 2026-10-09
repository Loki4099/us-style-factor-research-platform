"""Technical imported aliases resolve to one listing; real venue changes remain temporal."""

from uuid import UUID

from sqlalchemy import text


def listing_aliases(engine):
    with engine.connect() as c:
        if not c.scalar(text("SELECT to_regclass('catalog.listing_identity_resolution')")):
            return {}
        return {
            r[0]: r[1]
            for r in c.execute(
                text(
                    "SELECT alias_listing_sid,canonical_listing_sid FROM "
                    "catalog.listing_identity_resolution"
                )
            )
        }


def canonical_listing(engine, listing_sid):
    value = UUID(str(listing_sid))
    aliases = listing_aliases(engine)
    target = aliases.get(value, value)
    if target in aliases:
        raise ValueError("listing_identity_chain_requires_flattened_migration")
    return target


def validate_listing_pair(old, target):
    if old["listing_sid"] == target["listing_sid"]:
        raise ValueError("listing_identity_same_record")
    if old["venue_mic"] != "UNRESOLVED" or target["venue_mic"] == "UNRESOLVED":
        raise ValueError("listing_identity_not_import_alias")
    for field in (
        "security_sid",
        "market_key",
        "currency",
        "calendar_key",
        "valid_from",
        "valid_to",
    ):
        if old[field] != target[field]:
            raise ValueError("listing_identity_metadata_differs:" + field)


def canonical_states(engine, states):
    """Build new publication rows; immutable old releases are never edited in place."""
    from dataclasses import replace

    aliases = listing_aliases(engine)
    rows = tuple(replace(s, listing_sid=aliases.get(s.listing_sid, s.listing_sid)) for s in states)
    with engine.connect() as c:
        transitions = list(
            c.execute(
                text("""SELECT from_listing_sid,to_listing_sid,effective_from
            FROM catalog.listing_transition WHERE known_at<=now() ORDER BY effective_from""")
            ).mappings()
        )
    return temporal_listing_states(rows, transitions)


def temporal_listing_states(states, transitions):
    """Split true venue transfers at the evidenced date; never relabel earlier states."""
    from dataclasses import replace

    rows = tuple(states)
    for transition in transitions:
        result = []
        boundary = transition["effective_from"]
        for state in rows:
            if (
                state.listing_sid != transition["from_listing_sid"]
                or state.effective_from is None
                or state.effective_to is None
                or state.effective_to <= boundary
            ):
                result.append(state)
                continue
            if state.effective_from < boundary:
                result.append(replace(state, effective_to=boundary))
            result.append(
                replace(
                    state,
                    listing_sid=transition["to_listing_sid"],
                    effective_from=max(state.effective_from, boundary),
                )
            )
        rows = tuple(result)
    return rows
