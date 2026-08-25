from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import Engine, bindparam, text

REQUIRED_DAILY_BAR_COLUMNS: Final = frozenset(
    {
        "asset_id",
        "session_date",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "close_adj",
        "adjustment_factor",
        "volume_raw",
    }
)


@dataclass(frozen=True, slots=True)
class MarketInputBatch:
    """One validated Stage-0 market panel with explicit volume identities."""

    inputs: dict[str, pd.Series]
    row_count: int
    asset_count: int
    coverage_start: pd.Timestamp
    coverage_end: pd.Timestamp

    @classmethod
    def from_daily_bars(cls, bars: pd.DataFrame) -> MarketInputBatch:
        missing_columns = sorted(REQUIRED_DAILY_BAR_COLUMNS - set(bars.columns))
        if missing_columns:
            raise ValueError(f"daily bars are missing required columns: {missing_columns}")
        if bars.empty:
            raise ValueError("daily bars must not be empty")

        normalized = bars.copy()
        normalized["asset_id"] = normalized["asset_id"].astype(str)
        normalized["session_date"] = pd.to_datetime(normalized["session_date"])
        if normalized.duplicated(["asset_id", "session_date"]).any():
            raise ValueError("daily bars contain duplicate asset/session rows")
        normalized = normalized.sort_values(["asset_id", "session_date"])
        index = pd.MultiIndex.from_frame(
            normalized[["asset_id", "session_date"]],
            names=["asset_id", "session_date"],
        )

        numeric_columns = REQUIRED_DAILY_BAR_COLUMNS - {"asset_id", "session_date"}
        numeric = {
            key: pd.Series(
                pd.to_numeric(normalized[key], errors="coerce").to_numpy(dtype="float64"),
                index=index,
                name=key,
            )
            for key in numeric_columns
        }
        factor = numeric["adjustment_factor"]
        if factor.isna().any() or (factor <= 0).any():
            raise ValueError("adjustment_factor must be finite and positive on every bar")
        close_raw = numeric["close_raw"]
        expected_close = close_raw * factor
        if not np.allclose(
            expected_close.to_numpy(),
            numeric["close_adj"].to_numpy(),
            rtol=1e-10,
            atol=1e-10,
            equal_nan=True,
        ):
            raise ValueError("close_adj does not equal close_raw*adjustment_factor")

        split_ratio = pd.Series(1.0, index=index, name="split_ratio")
        if "split_ratio" in normalized.columns:
            reported_splits = pd.Series(
                pd.to_numeric(normalized["split_ratio"], errors="coerce")
                .fillna(0.0)
                .to_numpy(dtype="float64"),
                index=index,
            )
            if (reported_splits < 0).any():
                raise ValueError("split_ratio must be non-negative")
            split_ratio = reported_splits.mask(reported_splits == 0, 1.0)
        future_split_product = split_ratio.groupby(level="asset_id", sort=False).transform(
            lambda values: values.iloc[::-1].cumprod().iloc[::-1] / values
        )
        close_split_adjusted = close_raw / future_split_product

        inputs = {
            "open_raw": numeric["open_raw"],
            "high_raw": numeric["high_raw"],
            "low_raw": numeric["low_raw"],
            "close_raw": close_raw,
            "open_adj": numeric["open_raw"] * factor,
            "high_adj": numeric["high_raw"] * factor,
            "low_adj": numeric["low_raw"] * factor,
            "close_adj": numeric["close_adj"],
            "close_split_adjusted": close_split_adjusted,
            "adjustment_factor": factor,
            "split_ratio": split_ratio,
            "volume_provider_split_normalized": numeric["volume_raw"],
            "volume_qlib_adjusted": numeric["volume_raw"] / factor,
        }
        if any(np.isinf(value.to_numpy()).any() for value in inputs.values()):
            raise ValueError("Stage-0 inputs must not contain infinity")
        return cls(
            inputs=inputs,
            row_count=len(normalized),
            asset_count=normalized["asset_id"].nunique(),
            coverage_start=normalized["session_date"].min(),
            coverage_end=normalized["session_date"].max(),
        )


def qlib_adjusted_volume(volume: Decimal, adjustment_factor: Decimal) -> Decimal:
    if not volume.is_finite() or volume < 0:
        raise ValueError("volume must be finite and non-negative")
    if not adjustment_factor.is_finite() or adjustment_factor <= 0:
        raise ValueError("adjustment_factor must be finite and positive")
    return volume / adjustment_factor


def load_market_input_batch(
    engine: Engine,
    *,
    dataset_publication_id: UUID,
    asset_ids: tuple[UUID, ...],
    coverage_start: str,
    coverage_end: str,
) -> MarketInputBatch:
    if not asset_ids:
        raise ValueError("asset_ids must not be empty")
    statement = text(
        """
        SELECT bar.asset_id,bar.session_date,bar.open_raw,bar.high_raw,bar.low_raw,
               bar.close_raw,bar.close_adj,bar.adjustment_factor,bar.volume_raw,
               COALESCE(action.split_ratio,0) AS split_ratio
          FROM data.daily_bar bar
          LEFT JOIN data.corporate_action action
            ON action.dataset_publication_id=bar.dataset_publication_id
           AND action.asset_id=bar.asset_id
           AND action.effective_date=bar.session_date
         WHERE bar.dataset_publication_id=:dataset
           AND bar.asset_id IN :asset_ids
           AND bar.session_date BETWEEN :coverage_start AND :coverage_end
         ORDER BY bar.asset_id,bar.session_date
        """
    ).bindparams(bindparam("asset_ids", expanding=True))
    with engine.connect() as connection:
        bars = pd.read_sql_query(
            statement,
            connection,
            params={
                "dataset": dataset_publication_id,
                "asset_ids": asset_ids,
                "coverage_start": coverage_start,
                "coverage_end": coverage_end,
            },
        )
    return MarketInputBatch.from_daily_bars(bars)
