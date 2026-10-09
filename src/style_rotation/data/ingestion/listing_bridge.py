"""Verify legacy listing-coordinate aliases before joining historical prices."""

import numpy as np
import pandas as pd


def bridge_listing(old, fresh, source, target, security_by_listing, *, transition=None):
    if (
        source not in security_by_listing
        or target not in security_by_listing
        or security_by_listing[source] != security_by_listing[target]
    ):
        raise ValueError("listing_bridge_security_identity_differs")
    left = old.loc[old.listing_sid.astype(str).eq(target)].copy()
    right = fresh.loc[fresh.listing_sid.astype(str).eq(source)].copy()
    for frame in (left, right):
        frame["session_date"] = pd.to_datetime(frame.session_date)
        if frame.session_date.duplicated().any():
            raise ValueError("listing_bridge_duplicate_session")
    overlap = left.merge(right, on="session_date", suffixes=("_old", "_new"))
    if len(overlap) < 3:
        if transition is None or str(transition.to_listing_sid) != str(source):
            raise ValueError("listing_bridge_insufficient_overlap")
        # A reviewed venue transfer is established by issuer/exchange evidence,
        # not inferred from similar prices. One exact last-session anchor can
        # connect its new coordinate; arbitrary aliases still need 3 overlaps.
        from datetime import timedelta

        from style_rotation.data.calendar import XNYSCalendarGenerator

        days = (
            XNYSCalendarGenerator()
            .generate(
                transition.effective_from - timedelta(days=10),
                transition.effective_from - timedelta(days=1),
            )
            .sessions
        )
        anchor = pd.Timestamp(days[-1].session_date)
        if overlap.empty or overlap.session_date.max() != anchor:
            raise ValueError("listing_transfer_previous_session_anchor_missing")
        lineage = left.loc[left.session_date.eq(anchor)]
        origins = set(lineage.get("source_listing_sid", lineage.listing_sid).astype(str))
        if str(transition.from_listing_sid) not in origins:
            raise ValueError("listing_transfer_anchor_has_wrong_listing")
        for field in ("cash_dividend", "capital_gain_distribution", "split_ratio"):
            if field + "_old" not in overlap or not np.allclose(
                overlap[field + "_old"], overlap[field + "_new"], rtol=0, atol=1e-8
            ):
                raise ValueError("listing_transfer_anchor_action_differs")
    for column in ("close_as_traded", "close_provider_split_normalized"):
        for suffix in ("_old", "_new"):
            values = pd.to_numeric(overlap[column + suffix], errors="coerce")
            if not np.isfinite(values).all() or not values.gt(0).all():
                raise ValueError("listing_bridge_invalid_price")
    if not np.allclose(
        overlap.close_as_traded_old, overlap.close_as_traded_new, rtol=1e-4, atol=1e-5
    ):
        raise ValueError("listing_bridge_as_traded_prices_differ")
    ratios = (
        overlap.close_provider_split_normalized_old / overlap.close_provider_split_normalized_new
    )
    if not np.allclose(ratios, ratios.iloc[0], rtol=1e-4, atol=1e-8):
        raise ValueError("listing_bridge_coordinate_is_not_constant")
    right["listing_sid"] = target
    return right


def repair_truncated_split_coordinate(old, fresh, source, target, security_by_listing):
    """Return a corrected copy only when later split evidence explains the entire discrepancy."""
    from style_rotation.data.ingestion.price_basis import restore_as_traded_close

    if security_by_listing.get(source) is None or (
        security_by_listing.get(source) != security_by_listing.get(target)
    ):
        raise ValueError("listing_bridge_security_identity_differs")
    left = old.loc[old.listing_sid.astype(str).eq(target)].copy()
    right = fresh.loc[fresh.listing_sid.astype(str).eq(source)].copy()
    if left.empty or right.empty:
        raise ValueError("split_repair_requires_both_histories")
    left["session_date"] = pd.to_datetime(left.session_date)
    right["session_date"] = pd.to_datetime(right.session_date)
    cutoff = left.session_date.max()
    later = right.loc[right.session_date.gt(cutoff) & right.split_ratio.ne(0)]
    if later.empty:
        raise ValueError("split_repair_requires_later_action_evidence")
    overlap = left.merge(right, on="session_date", suffixes=("_old", "_new"))
    if len(overlap) < 3 or not np.allclose(
        overlap.close_provider_split_normalized_old,
        overlap.close_provider_split_normalized_new,
        rtol=1e-4,
        atol=1e-8,
    ):
        raise ValueError("split_repair_normalized_coordinate_differs")
    inside = left[["listing_sid", "session_date", "split_ratio"]]
    outside = later[["listing_sid", "session_date", "split_ratio"]].assign(listing_sid=target)
    legacy = restore_as_traded_close(
        left, inside.rename(columns={"session_date": "effective_date"}), coordinate_through=cutoff
    )
    if not np.allclose(legacy, left.close_as_traded, rtol=1e-4, atol=1e-5):
        raise ValueError("split_repair_legacy_algorithm_not_confirmed")
    actions = pd.concat([inside, outside], ignore_index=True).rename(
        columns={"session_date": "effective_date"}
    )
    left["close_as_traded"] = restore_as_traded_close(
        left, actions, coordinate_through=right.session_date.max()
    )
    # The normal identity and price gate remains mandatory after correction.
    bridge_listing(left, right, source, target, security_by_listing)
    return left, outside.to_dict(orient="records")
