from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime

import pandas as pd
import pytest

from style_rotation.data.acceptance import validate_population_market_frame
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    ResolvedAssetPool,
    _apply_asset_state,
)


def test_eligible_market_acceptance_uses_quality_not_a_fixed_inventory_count() -> None:
    security_sid = uuid.uuid4()
    listing_sid = uuid.uuid4()
    pool = _pool(security_sid=security_sid, listing_sid=listing_sid)
    frame = _frame(security_sid=security_sid, listing_sid=listing_sid)

    report = validate_population_market_frame(pool, frame)

    assert report["security_count"] == 1
    assert report["canonical_total_return_coordinate"] is True


def test_eligible_market_acceptance_rejects_provider_adjusted_price_as_canonical() -> None:
    security_sid = uuid.uuid4()
    listing_sid = uuid.uuid4()
    pool = _pool(security_sid=security_sid, listing_sid=listing_sid)
    frame = _frame(security_sid=security_sid, listing_sid=listing_sid)
    frame["adj_close"] = frame["close_adj"]

    with pytest.raises(ValueError, match="provider adjusted price leaked"):
        validate_population_market_frame(pool, frame)


def test_eligible_market_acceptance_rejects_an_unclassified_loaded_security() -> None:
    security_sid = uuid.uuid4()
    listing_sid = uuid.uuid4()
    pool = _pool(security_sid=security_sid, listing_sid=listing_sid)
    frame = _frame(security_sid=uuid.uuid4(), listing_sid=listing_sid)

    with pytest.raises(ValueError, match="available Securities"):
        validate_population_market_frame(pool, frame)


def test_eligible_market_acceptance_allows_only_machine_precision_geometry_drift() -> None:
    security_sid = uuid.uuid4()
    listing_sid = uuid.uuid4()
    pool = _pool(security_sid=security_sid, listing_sid=listing_sid)
    frame = _frame(security_sid=security_sid, listing_sid=listing_sid)
    frame.loc[0, "high_adj"] = frame.loc[0, "close_adj"] - 1e-14

    assert validate_population_market_frame(pool, frame)["canonical_total_return_coordinate"]

    frame.loc[0, "high_adj"] = frame.loc[0, "close_adj"] - 1e-6
    with pytest.raises(ValueError, match="adjusted high"):
        validate_population_market_frame(pool, frame)


@pytest.mark.parametrize("session_axis", ["column", "index"])
def test_research_asset_state_applies_half_open_pit_intervals_per_security(
    session_axis: str,
) -> None:
    security_a = uuid.uuid4()
    security_b = uuid.uuid4()
    listing_a = uuid.uuid4()
    listing_b = uuid.uuid4()
    base = _pool(security_sid=security_a, listing_sid=listing_a)
    interval = base.asset_states[0]
    pool = replace(
        base,
        profile="research_backtest",
        membership_mode="point_in_time_interval",
        asset_states=(
            replace(
                interval,
                effective_from=date(2026, 1, 3),
                effective_to=date(2026, 1, 5),
                observed_at=None,
            ),
            replace(
                interval,
                effective_from=date(2026, 1, 6),
                effective_to=None,
                observed_at=None,
            ),
            replace(
                interval,
                security_sid=security_b,
                listing_sid=listing_b,
                security_key="fixture-b",
                effective_from=date(2026, 1, 1),
                effective_to=None,
                observed_at=None,
                data_admitted=False,
            ),
        ),
    )
    frame = pd.DataFrame(
        {
            "security_sid": [
                str(security_a),
                str(security_b),
                str(security_a),
                str(security_a),
                str(security_a),
            ],
            "session_date": pd.to_datetime(
                ["2026-01-06", "2026-01-04", "2026-01-05", "2026-01-03", "2026-01-02"]
            ),
            "value": [6, 104, 5, 3, 2],
        },
        index=[40, 10, 30, 20, 50],
    )
    if session_axis == "index":
        frame = frame.set_index("session_date", append=True)

    selected = _apply_asset_state(pool, frame)

    assert selected["value"].tolist() == [3, 6]


def _pool(*, security_sid: uuid.UUID, listing_sid: uuid.UUID) -> ResolvedAssetPool:
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid4(),
        profile="production_current",
        activation_channel="fixture",
        head_generation=1,
        universe_definition_id=uuid.uuid4(),
        universe_key="fixture",
        membership_mode="current_snapshot",
        membership_revision_id=uuid.uuid4(),
        data_binding_set_id=uuid.uuid4(),
        quality_gate_id=uuid.uuid4(),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=date(2026, 9, 1),
        coverage_end=date(2026, 9, 2),
        release_fingerprint="a" * 64,
        bindings=(),
        asset_states=(
            AssetPoolAssetState(
                security_sid=security_sid,
                listing_sid=listing_sid,
                security_key="fixture",
                name="Fixture",
                market_key="US",
                instrument_family="stock",
                venue_mic="XNYS",
                currency="USD",
                calendar_key="XNYS",
                effective_from=None,
                effective_to=None,
                observed_at=datetime(2026, 9, 3, tzinfo=UTC),
                data_admitted=True,
                reason_codes=(),
            ),
        ),
    )


def _frame(*, security_sid: uuid.UUID, listing_sid: uuid.UUID) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "listing_sid": [str(listing_sid)],
            "session_date": pd.to_datetime(["2026-09-02"]),
            "security_sid": [str(security_sid)],
            "currency": ["USD"],
            "open_provider_split_normalized": [100.0],
            "high_provider_split_normalized": [102.0],
            "low_provider_split_normalized": [99.0],
            "close_provider_split_normalized": [101.0],
            "close_as_traded": [101.0],
            "volume_provider_split_normalized": [1_000.0],
            "cash_dividend": [0.0],
            "capital_gain_distribution": [0.0],
            "split_ratio": [1.0],
            "period_return": [0.01],
            "total_return_index": [101.0],
            "adjustment_factor": [1.0],
            "open_adj": [100.0],
            "high_adj": [102.0],
            "low_adj": [99.0],
            "close_adj": [101.0],
            "source_as_of_at": [datetime(2026, 9, 3, tzinfo=UTC)],
            "source_row_fingerprint": ["b" * 64],
        }
    )
