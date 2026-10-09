from __future__ import annotations

import hashlib
from datetime import date, datetime

import pandas as pd

from style_rotation.data.etf.canonical import parse_yahoo_chart_snapshot
from style_rotation.data.total_return import calculate_total_return_ohlc


def clean_yahoo_chart_payload(
    payload: bytes,
    *,
    symbol: str,
    listing_sid: str,
    security_sid: str,
    as_of_at: datetime,
    exclude_incomplete_observations: bool = False,
    exclude_invalid_observations: bool = False,
    coordinate_required_start: date | None = None,
    listing_start: date | None = None,
    distributions=(),
) -> pd.DataFrame:
    """Clean one Listing's exact Yahoo chart response into the canonical axis."""

    parsed = parse_yahoo_chart_snapshot(
        payload,
        symbol=symbol,
        security_sid=security_sid,
        listing_sid=listing_sid,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        incomplete_bar_policy=(
            "exclude_observation" if exclude_incomplete_observations else "block_snapshot"
        ),
        invalid_bar_policy=(
            "exclude_observation" if exclude_invalid_observations else "block_snapshot"
        ),
        coordinate_required_start=coordinate_required_start,
        listing_start=listing_start,
    )
    rows: list[dict[str, object]] = []
    for item in parsed.rows:
        if item["total_return_index"] is None:
            raise ValueError("Yahoo chart has a broken total-return action chain")
        provider = item["provider_split_normalized_ohlcv"]
        cash_distributions = item["cash_distributions"]
        split = item["split_event"]
        assert isinstance(provider, dict)
        assert isinstance(cash_distributions, dict)
        assert isinstance(split, dict)
        rows.append(
            {
                "listing_sid": listing_sid,
                "security_sid": security_sid,
                "session_date": item["session_date"],
                "currency": item["currency"],
                "open_provider_split_normalized": provider["open"],
                "high_provider_split_normalized": provider["high"],
                "low_provider_split_normalized": provider["low"],
                "close_provider_split_normalized": provider["close"],
                "close_as_traded": item["raw_as_traded_ohlcv"]["close"],
                "provider_adj_close_evidence": item["provider_adj_close"],
                "volume_provider_split_normalized": provider["volume"],
                "cash_dividend": cash_distributions["dividend"],
                "capital_gain_distribution": cash_distributions["capital_gain"],
                "split_ratio": split["ratio"],
                "source_as_of_at": as_of_at,
                "source_row_fingerprint": item["row_fingerprint"],
            }
        )
    if not rows:
        raise ValueError("Yahoo chart contains no canonical market rows")
    frame = pd.DataFrame(rows)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    numeric = tuple(
        key
        for key in frame.columns
        if key
        not in {
            "listing_sid",
            "security_sid",
            "session_date",
            "currency",
            "source_as_of_at",
            "source_row_fingerprint",
        }
    )
    frame[list(numeric)] = frame[list(numeric)].apply(pd.to_numeric, errors="coerce")
    frame = frame.set_index(["listing_sid", "session_date"]).sort_index()
    cleaned = build_total_return_panel(frame)
    if distributions:
        from style_rotation.data.security_distribution import apply_distribution_facts
        cleaned = apply_distribution_facts(cleaned.reset_index(), distributions).set_index(
            ["listing_sid", "session_date"]).sort_index()
    cleaned.attrs["cleaning_findings"] = parsed.findings
    return cleaned


def merge_canonical_increment(
    parent: pd.DataFrame | None,
    updates: tuple[pd.DataFrame, ...],
) -> pd.DataFrame:
    if not updates:
        raise ValueError("canonical increment requires at least one update")
    combined_updates = pd.concat(updates).sort_index()
    if combined_updates.index.has_duplicates:
        combined_updates = combined_updates[~combined_updates.index.duplicated(keep="last")]
    if parent is None:
        return build_total_return_panel(combined_updates)
    if not isinstance(parent.index, pd.MultiIndex) or tuple(parent.index.names) != (
        "listing_sid",
        "session_date",
    ):
        raise ValueError("parent canonical panel has an invalid index")
    # Only a changed listing needs a return-chain rebuild. Volume corrections
    # alter facts/provenance, not prices; a new tail uses one existing anchor.
    from style_rotation.data.market_numeric import numeric_equal

    derived = ("period_return", "total_return_index", "adjustment_factor",
               "open_adj", "high_adj", "low_adj", "close_adj")
    economic = ("open_provider_split_normalized", "high_provider_split_normalized",
                "low_provider_split_normalized", "close_provider_split_normalized",
                "close_as_traded", "cash_dividend", "capital_gain_distribution", "split_ratio",
                "security_distribution_value")
    facts = (*economic, "volume_provider_split_normalized")
    parents = {str(k): g for k, g in parent.groupby(level="listing_sid", sort=False)}
    results = []
    counters = dict(reused_listing_count=0, appended_listing_count=0,
                    volume_corrected_listing_count=0, rebuilt_listing_count=0)
    for sid, update in combined_updates.groupby(level="listing_sid", sort=False):
        old = parents.pop(str(sid), None)
        if old is None or not set(derived) <= set(old):
            results.append(build_total_return_panel(update))
            counters["rebuilt_listing_count"] += 1
            continue
        common = old.index.intersection(update.index)
        new = update.loc[~update.index.isin(old.index)]
        changed = set()
        for column in facts:
            if column not in old or column not in update:
                if column == "security_distribution_value":
                    present = update if column in update else old
                    if column in present and present.loc[common, column].fillna(0).ne(0).any():
                        changed.add(column)
                continue
            left, right = old.loc[common, column], update.loc[common, column]
            if not numeric_equal(column, left.fillna(0) if column == "security_distribution_value" else left,
                                 right.fillna(0) if column == "security_distribution_value" else right):
                changed.add(column)
        inserted = not new.empty and new.index.get_level_values("session_date").min() <= (
            old.index.get_level_values("session_date").max()
        )
        if not len(common) or inserted or changed.intersection(economic):
            retained = old.loc[~old.index.isin(update.index)]
            results.append(build_total_return_panel(pd.concat([retained, update]).sort_index()))
            counters["rebuilt_listing_count"] += 1
            continue
        result = old.copy()
        if changed:
            # Retain exact old price coordinates and update only genuinely changed
            # facts. New source times must not rewrite every unchanged overlap row.
            for key in common:
                if not numeric_equal("volume_provider_split_normalized",
                                     old.loc[key, "volume_provider_split_normalized"],
                                     update.loc[key, "volume_provider_split_normalized"]):
                    for column in ("volume_provider_split_normalized", "source_as_of_at",
                                   "source_row_fingerprint"):
                        if column in update:
                            result.loc[key, column] = update.loc[key, column]
            counters["volume_corrected_listing_count"] += 1
        if not new.empty:
            anchor = result.sort_index().iloc[-1:]
            tail = build_total_return_panel(pd.concat([anchor, new]).sort_index())
            scale = float(anchor.iloc[0].total_return_index)
            for column in derived[1:]:
                tail[column] = tail[column] * scale
            result = pd.concat([result, tail.iloc[1:]]).sort_index()
            counters["appended_listing_count"] += 1
        elif not changed:
            counters["reused_listing_count"] += 1
        results.append(result)
    counters["reused_listing_count"] += len(parents)
    results.extend(parents.values())
    merged = pd.concat(results).sort_index()
    merged.attrs["incremental_maintenance"] = counters
    return merged


def build_total_return_panel(frame: pd.DataFrame) -> pd.DataFrame:
    """Apply the unique v0.24 total-return contract to a Listing panel."""

    required = {
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "cash_dividend",
    }
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"canonical action rebuild is missing columns: {missing}")
    if frame.empty:
        raise ValueError("canonical action rebuild requires at least one row")
    if not isinstance(frame.index, pd.MultiIndex) or tuple(frame.index.names) != (
        "listing_sid",
        "session_date",
    ):
        raise ValueError("canonical action rebuild requires Listing/session identity")
    if frame.index.has_duplicates:
        raise ValueError("canonical action rebuild contains duplicate Listing sessions")
    rebuilt: list[pd.DataFrame] = []
    for listing_sid, listing in frame.groupby(level="listing_sid", sort=True):
        listing = listing.sort_index().copy()
        if "security_sid" in listing:
            security_sids = tuple(sorted(set(listing["security_sid"].astype(str))))
            if len(security_sids) != 1:
                raise ValueError(f"Listing {listing_sid} maps to multiple Security identities")
        result = calculate_total_return_ohlc(
            base_session_is_anchor=True,
            security_distribution_value=(listing["security_distribution_value"].fillna(0.0)
                if "security_distribution_value" in listing else None),
            open_price=pd.to_numeric(
                listing["open_provider_split_normalized"], errors="coerce"
            ).to_numpy(),
            high_price=pd.to_numeric(
                listing["high_provider_split_normalized"], errors="coerce"
            ).to_numpy(),
            low_price=pd.to_numeric(
                listing["low_provider_split_normalized"], errors="coerce"
            ).to_numpy(),
            close_price=pd.to_numeric(
                listing["close_provider_split_normalized"], errors="coerce"
            ).to_numpy(),
            cash_dividend=pd.to_numeric(listing["cash_dividend"], errors="coerce").fillna(0.0),
            capital_gain_distribution=(
                pd.to_numeric(listing["capital_gain_distribution"], errors="coerce").fillna(0.0)
                if "capital_gain_distribution" in listing
                else pd.Series(0.0, index=listing.index)
            ),
        )
        listing["period_return"] = result.period_return
        listing["total_return_index"] = result.total_return_index
        listing["adjustment_factor"] = result.adjustment_factor
        listing["open_adj"] = result.open_adjusted
        listing["high_adj"] = result.high_adjusted
        listing["low_adj"] = result.low_adjusted
        listing["close_adj"] = result.close_adjusted
        rebuilt.append(listing)
    result = pd.concat(rebuilt).sort_index()
    # Yahoo Adj Close has already served its parser-level reconciliation role.
    # It must not cross the canonical Dataset boundary.
    result = result.drop(columns=["provider_adj_close_evidence"], errors="ignore")
    if result[["open_adj", "high_adj", "low_adj", "close_adj"]].isna().any(axis=None):
        raise ValueError("canonical total-return adjustment produced missing OHLC")
    return result
