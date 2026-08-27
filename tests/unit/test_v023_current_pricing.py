from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from style_rotation.data.refresh.current_pricing import (
    CurrentPriceObservation,
    CurrentPricingSnapshot,
)


def _observation(*, raw_close: float = 100.0) -> CurrentPriceObservation:
    return CurrentPriceObservation(
        security_id=uuid.uuid4(),
        provider_symbol="SPY",
        raw_close=raw_close,
        pricing_session=date(2026, 8, 25),
        raw_snapshot_artifact_id=uuid.uuid4(),
    )


def test_current_pricing_identity_is_deterministic_and_raw_only() -> None:
    observation = _observation()
    snapshot = CurrentPricingSnapshot(
        dataset_key="us_etf_daily_market_exact20",
        pricing_session=observation.pricing_session,
        fetched_at=datetime(2026, 8, 26, 1, tzinfo=UTC),
        provider_key="yahoo_yfinance",
        freshness_status="fresh",
        freshness_reason="target_session_complete",
        observations=(observation,),
    )

    assert snapshot.fingerprint == snapshot.model_copy().fingerprint
    assert "raw_close" in snapshot.model_dump_json()
    assert "close_adj" not in snapshot.model_dump_json()


def test_current_pricing_rejects_bad_or_mixed_session_prices() -> None:
    with pytest.raises(ValidationError):
        _observation(raw_close=0)
    observation = _observation()
    with pytest.raises(ValidationError, match="share one session"):
        CurrentPricingSnapshot(
            dataset_key="us_etf_daily_market_exact20",
            pricing_session=date(2026, 8, 24),
            fetched_at=datetime(2026, 8, 26, 1, tzinfo=UTC),
            provider_key="yahoo_yfinance",
            freshness_status="fresh",
            freshness_reason="target_session_complete",
            observations=(observation,),
        )
