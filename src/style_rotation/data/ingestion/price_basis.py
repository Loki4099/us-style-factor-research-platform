"""Reconstruct raw close using the full split coordinate, not just the bar window."""

import numpy as np
import pandas as pd


def restore_as_traded_close(bars, actions, *, coordinate_through):
    """A split affects strictly earlier sessions, including bars before this window.

    Caller must supply all events through the provider coordinate anchor. This
    reconstructs a price basis; it does not backdate the availability of evidence.
    """
    result = pd.Series(index=bars.index, dtype="float64")
    if not bars.index.is_unique:
        raise ValueError("price_basis_duplicate_row_index")
    actions = actions.copy()
    actions["effective_date"] = pd.to_datetime(actions.effective_date)
    if actions.effective_date.isna().any():
        raise ValueError("price_basis_invalid_action_date")
    ratios = pd.to_numeric(actions.split_ratio, errors="coerce")
    if not np.isfinite(ratios).all() or ratios.lt(0).any():
        raise ValueError("price_basis_invalid_split_ratio")
    actions["split_ratio"] = ratios
    actions = actions.loc[
        actions.effective_date.le(pd.Timestamp(coordinate_through)) & ratios.gt(0)
    ]
    if actions.duplicated(["listing_sid", "effective_date"]).any():
        raise ValueError("price_basis_duplicate_split_event")
    for listing, rows in bars.groupby("listing_sid", sort=False):
        dates = pd.to_datetime(rows.session_date)
        closes = pd.to_numeric(rows.close_provider_split_normalized, errors="coerce")
        if dates.isna().any() or dates.gt(pd.Timestamp(coordinate_through)).any():
            raise ValueError("price_basis_invalid_coordinate_anchor")
        if not np.isfinite(closes).all() or closes.le(0).any():
            raise ValueError("price_basis_invalid_close")
        events = actions.loc[actions.listing_sid.eq(listing)].sort_values("effective_date")
        factors = np.append(np.cumprod(events.split_ratio.to_numpy()[::-1])[::-1], 1.0)
        indices = np.searchsorted(events.effective_date.to_numpy(), dates.to_numpy(), side="right")
        values = closes.to_numpy() * factors[indices]
        if not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError("price_basis_invalid_reconstruction")
        result.loc[rows.index] = values
    return result
