from __future__ import annotations

import uuid
from datetime import date

import pandas as pd

from style_rotation.data.refresh.stock_current import (
    _daily_bar_insert_payload,
    _provider_exclusion_start,
)
from style_rotation.runtime.current_stock_environment import (
    _cohort_publication_version,
)


def test_failed_overlay_subject_is_excluded_only_after_frozen_fallback_ends() -> None:
    assert _provider_exclusion_start(date(2026, 6, 30)) == date(2026, 7, 1)
    assert _provider_exclusion_start(date(2023, 12, 29)) == date(2024, 1, 1)


def test_current_environment_appends_a_cohort_successor_for_same_dataset() -> None:
    assert _cohort_publication_version(12, None) == 12
    assert _cohort_publication_version(12, 12) == 13
    assert _cohort_publication_version(13, 12) == 13


def test_daily_bar_projection_keeps_every_raw_ohlc_on_provider_split_axis() -> None:
    asset_id = uuid.uuid4()
    index = pd.MultiIndex.from_tuples(
        [(str(asset_id), pd.Timestamp("2026-08-14"))],
        names=["asset_id", "session_date"],
    )
    frame = pd.DataFrame(
        {
            "open_provider_split_adj": [64.0],
            "high_provider_split_adj": [66.0],
            "low_provider_split_adj": [63.0],
            "close_provider_split_adj": [65.0],
            # The reconstructed as-traded close is deliberately different
            # around a later split and must not leak into data.daily_bar.
            "close_raw": [195.0],
            "open_adj": [64.0],
            "high_adj": [66.0],
            "low_adj": [63.0],
            "close_adj": [65.0],
            "adjustment_factor": [1.0],
            "volume_raw": [1_000],
        },
        index=index,
    )

    payload = _daily_bar_insert_payload(
        frame,
        dataset_publication_id=uuid.uuid4(),
        target_session=date(2026, 8, 21),
    )

    assert payload[0]["close_raw"] == 65.0
    assert payload[0]["close_adj"] == payload[0]["close_raw"] * payload[0]["factor"]
