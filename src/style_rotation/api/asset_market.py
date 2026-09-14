"""Read-only, revision-bound market observations for asset profiles."""

from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

import pandas as pd
from pydantic import BaseModel

from style_rotation.data.asset_pool import AssetPoolService


class MarketBar(BaseModel):
    session_date: date
    close: float
    volume: float | None = None


class AssetMarketView(BaseModel):
    security_sid: UUID
    revision_id: UUID
    price_basis: str = "total_return_adjusted_close"
    bars: list[MarketBar]


def read_asset_market(
    pools: AssetPoolService, root: Path, channel: str, security_sid: UUID
) -> AssetMarketView:
    pool = pools.resolve(profile="research_backtest", activation_channel=channel)
    member = next((s for s in pool.asset_states if s.security_sid == security_sid), None)
    if member is None:
        raise LookupError("asset_not_in_selected_pool")
    binding = pool.binding("valuation_market")
    end = min(pool.coverage_end, binding.coverage_end)
    # Profile observations are independent of historical pool membership eligibility.
    # Resolve listings from this bound pool, not all catalog versions of a Security.
    listings = sorted({str(s.listing_sid) for s in pool.asset_states
                       if s.security_sid == security_sid})
    frames = [pools.load_dataset(
        pool,
        role="valuation_market",
        data_root=root,
        start=binding.coverage_start,
        end=end,
        dataset_subject_key=listing,
        enforce_asset_state=False,
    ) for listing in listings]
    frame = pd.concat(frames, ignore_index=True)
    frame = frame.loc[frame.security_sid.astype(str) == str(security_sid)].sort_values(
        "session_date"
    )
    if not frame.empty:
        last = pd.to_datetime(frame.session_date).max().date()
        frame = frame.loc[pd.to_datetime(frame.session_date).dt.date >=
                          last - timedelta(days=3 * 366)]
    bars = []
    for row in frame.to_dict("records"):
        close = pd.to_numeric(row.get("close_adj"), errors="coerce")
        volume = pd.to_numeric(row.get("volume_provider_split_normalized"), errors="coerce")
        if pd.notna(close) and float(close) > 0:
            bars.append(
                MarketBar(
                    session_date=pd.Timestamp(row["session_date"]).date(),
                    close=float(close),
                    volume=float(volume) if pd.notna(volume) else None,
                )
            )
    return AssetMarketView(
        security_sid=security_sid, revision_id=binding.dataset_revision_id, bars=bars
    )
