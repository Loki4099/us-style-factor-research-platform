"""Verified incremental price joins for changing historical membership."""

import numpy as np
import pandas as pd

from style_rotation.data.ingestion.listing_bridge import bridge_listing
from style_rotation.data.ingestion.price_basis import restore_as_traded_close
from style_rotation.data.refresh.cleaning import build_total_return_panel


def append_verified_listing(
    history, recent, *, security_by_listing, source, target, transition=None
):
    """Keep old rows and bridge a new coordinate; completeness is a separate gate."""
    history = history.copy()
    history["session_date"] = pd.to_datetime(history.session_date)
    if set(history.listing_sid.astype(str)) != {target}:
        raise ValueError("historical_join_requires_one_target")
    mapped = bridge_listing(
        history, recent, source, target, security_by_listing, transition=transition
    )
    overlap = history.merge(mapped, on=["listing_sid", "session_date"], suffixes=("_old", "_new"))
    scale = float(
        (
            overlap.close_provider_split_normalized_old
            / overlap.close_provider_split_normalized_new
        ).iloc[-1]
    )
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("historical_join_invalid_scale")
    tail = mapped.loc[mapped.session_date.gt(history.session_date.max())].copy()
    for key in ("open", "high", "low", "close"):
        tail[f"{key}_provider_split_normalized"] *= scale
    tail["volume_provider_split_normalized"] /= scale
    for key in ("cash_dividend", "capital_gain_distribution", "security_distribution_value"):
        if key in tail:
            tail[key] *= scale
    return pd.concat([history, tail], ignore_index=True)


def canonical_from_facts(
    bars,
    actions,
    *,
    security_sid,
    coordinate_through,
    source_as_of_at=None,
    source_fingerprint=None,
):
    """Convert reviewed bounded raw replay to canonical coordinates, without filling."""
    from dataclasses import asdict

    from style_rotation.core.canonical import sha256_hexdigest

    if (source_as_of_at is None) != (source_fingerprint is None):
        raise ValueError("historical_facts_incomplete_source_identity")
    rows = []
    for bar in bars:
        bar.validate()
        if bar.price_basis != "provider_split_normalized":
            raise ValueError("historical_facts_wrong_price_basis")
        row = dict(
            listing_sid=str(bar.listing_sid),
            security_sid=str(security_sid),
            currency=bar.currency,
            session_date=pd.Timestamp(bar.session_date),
            cash_dividend=0.0,
            capital_gain_distribution=0.0,
            split_ratio=0.0,
        )
        for key in ("open", "high", "low", "close", "volume"):
            row[f"{key}_provider_split_normalized"] = float(getattr(bar, key))
        if source_as_of_at is not None:
            row["source_as_of_at"] = source_as_of_at
            row["source_row_fingerprint"] = sha256_hexdigest(
                dict(snapshot=source_fingerprint, bar=asdict(bar))
            )
        rows.append(row)
    frame = pd.DataFrame(rows)
    if frame.empty or frame.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("historical_facts_empty_or_duplicate")
    split_events = []
    seen_actions = set()
    for action in actions:
        action.validate()
        if action.event_kind not in {"split", "cash_dividend", "capital_gain_distribution"}:
            raise ValueError("historical_facts_unsupported_action")
        key = (str(action.listing_sid), action.effective_session, action.event_kind)
        if key in seen_actions:
            raise ValueError("historical_facts_duplicate_action")
        seen_actions.add(key)
        mask = frame.listing_sid.eq(str(action.listing_sid)) & frame.session_date.eq(
            pd.Timestamp(action.effective_session)
        )
        if action.event_kind == "split":
            split_events.append(
                dict(
                    listing_sid=str(action.listing_sid),
                    effective_date=action.effective_session,
                    split_ratio=float(action.split_ratio),
                )
            )
            frame.loc[mask, "split_ratio"] = float(action.split_ratio)
        else:
            if not mask.any():
                raise ValueError("historical_cash_action_missing_price_day")
            frame.loc[mask, action.event_kind] = float(action.cash_amount)
    events = pd.DataFrame(split_events, columns=["listing_sid", "effective_date", "split_ratio"])
    frame["close_as_traded"] = restore_as_traded_close(
        frame, events, coordinate_through=coordinate_through
    )
    return build_total_return_panel(
        frame.set_index(["listing_sid", "session_date"]).sort_index()
    ).reset_index()
