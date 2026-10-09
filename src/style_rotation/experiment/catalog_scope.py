"""Execution metadata from fixed asset identities, without legacy pool eligibility."""

from datetime import date

from style_rotation.data.asset_pool import AssetRuntimeScope


def catalog_runtime_metadata(identities, *, universe_key):
    from style_rotation.experiment.run_context import RunContextError, RunSecurityAssetState

    missing = [
        str(i.security_sid) for i in identities if not i.security_key or not i.instrument_family
    ]
    if missing:
        raise RunContextError("unified_asset_metadata_incomplete:" + ",".join(missing))
    states = tuple(
        sorted(
            (
                RunSecurityAssetState(
                    security_sid=i.security_sid,
                    listing_sid=listing.listing_sid,
                    security_key=i.security_key,
                    market_key=listing.market_key,
                    instrument_family=i.instrument_family,
                    currency=listing.currency,
                    calendar_key=listing.calendar_key,
                    effective_from=listing.valid_from,
                    effective_to=listing.valid_to,
                    # These rows supply coordinates only. v6 membership and trading must be
                    # read from unified_investment, not manufactured from catalog existence.
                    is_member=False,
                    has_usable_market_data=False,
                    is_tradable=False,
                    valuation_state="independent_qualification_required",
                    reason_codes=("catalog_coordinates_only",),
                )
                for i in identities
                for listing in i.listings
            ),
            key=lambda s: (
                str(s.security_sid),
                str(s.listing_sid),
                s.effective_from or date.min,
                s.effective_to or date.max,
                s.calendar_key,
                s.market_key,
                s.instrument_family,
                s.currency,
            ),
        )
    )
    scope = AssetRuntimeScope(
        universe_key,
        tuple(sorted({s.market_key for s in states})),
        tuple(sorted({s.instrument_family for s in states})),
        tuple(sorted({s.currency for s in states})),
        tuple(sorted({s.calendar_key for s in states})),
    )
    if not states or not scope.calendar_keys:
        raise RunContextError("unified_asset_metadata_empty")
    return scope, states


def catalog_sessions(boundary, pool, catalog, *, data_root, start, end):
    import pandas as pd

    scope, _ = catalog_runtime_metadata(catalog.identities, universe_key=pool.universe_key)
    frame = boundary.load_dataset(
        pool, role="calendar", data_root=data_root, start=start, end=end, enforce_asset_state=False
    )
    if not {"calendar_key", "session_date"} <= set(frame.columns):
        raise ValueError("experiment_window_calendar_schema_is_incomplete")
    keys = set(scope.calendar_keys)
    local = frame.loc[
        frame.calendar_key.astype(str).isin(keys), ["calendar_key", "session_date"]
    ].copy()
    local["session_date"] = pd.to_datetime(local.session_date).dt.date
    if local.duplicated(["calendar_key", "session_date"]).any():
        raise ValueError("experiment_window_calendar_has_duplicates")
    # Duplicates and the selected calendar keys were checked above. Counting
    # unique keys is equivalent to building a Python set for every daily group.
    counts = local.groupby("session_date", sort=True).calendar_key.nunique()
    sessions = tuple(day for day in counts.index[counts.eq(len(keys))] if start <= day <= end)
    if len(sessions) < 2:
        raise ValueError("experiment_window_calendar_has_insufficient_sessions")
    return sessions
