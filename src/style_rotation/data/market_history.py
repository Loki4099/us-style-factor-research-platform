"""Price-verified history extension with source provenance and stable old returns."""

import numpy as np
import pandas as pd

from style_rotation.data.ingestion.historical_prices import append_verified_listing
from style_rotation.data.refresh.cleaning import build_total_return_panel


def extend_listing_history(old, fresh):
    old, fresh = old.copy(), fresh.copy()
    for frame in (old, fresh):
        frame["session_date"] = pd.to_datetime(frame.session_date)
        if frame.empty or frame.session_date.duplicated().any():
            raise ValueError("asset_history_empty_or_duplicate")
    listings = set(old.listing_sid.astype(str)) | set(fresh.listing_sid.astype(str))
    securities = set(old.security_sid.astype(str)) | set(fresh.security_sid.astype(str))
    if len(listings) != 1 or len(securities) != 1:
        raise ValueError("asset_history_identity_differs")
    # Earlier provider rows are retained in the source file, but this incremental
    # path extends the right edge only. Historical backfill is a separate revision.
    fresh = fresh.loc[fresh.session_date.ge(old.session_date.min())].copy()
    if fresh.empty:
        raise ValueError("asset_history_no_overlapping_window")
    if set(old.session_date) & set(fresh.session_date) != set(
        fresh.loc[fresh.session_date.le(old.session_date.max()), "session_date"]
    ):
        raise ValueError("asset_history_requires_reviewed_historical_correction")
    listing = next(iter(listings))
    joined = append_verified_listing(
        old,
        fresh,
        security_by_listing={listing: next(iter(securities))},
        source=listing,
        target=listing,
    )
    joined = build_total_return_panel(
        joined.set_index(["listing_sid", "session_date"]).sort_index()
    ).reset_index()
    check = old[["session_date", "close_adj"]].merge(
        joined[["session_date", "close_adj"]], on="session_date", suffixes=("_old", "_new")
    )
    if len(check) != len(old) or not np.allclose(
        check.close_adj_old, check.close_adj_new, rtol=1e-7, atol=1e-8
    ):
        raise ValueError("asset_history_changed_prior_returns")
    return joined
