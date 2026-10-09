from datetime import date
from decimal import Decimal
from uuid import UUID

import numpy as np
import pandas as pd
import pytest

from style_rotation.data.ingestion.historical_prices import (
    append_verified_listing,
    canonical_from_facts,
)
from style_rotation.data.ingestion.repository import CorporateAction, MarketBar

S, L = UUID(int=1), UUID(int=2)


def bars():
    return [
        MarketBar(
            L,
            d.date(),
            "provider_split_normalized",
            "USD",
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(100),
        )
        for d in pd.date_range("2026-06-25", periods=5)
    ]


def test_split_and_dividend_are_applied_to_price_and_return_coordinates():
    actions = [
        CorporateAction(L, "split:1", "split", date(2026, 6, 28), split_ratio=Decimal(2)),
        CorporateAction(L, "div:1", "cash_dividend", date(2026, 6, 29), Decimal(1), "USD"),
    ]
    frame = canonical_from_facts(
        bars(), actions, security_sid=S, coordinate_through=date(2026, 6, 29)
    )
    assert frame.close_as_traded.tolist() == [20.0, 20.0, 20.0, 10.0, 10.0]
    assert frame.period_return.iloc[-1] == pytest.approx(0.1)
    with pytest.raises(ValueError, match="duplicate_action"):
        canonical_from_facts(
            bars(), actions + actions[:1], security_sid=S, coordinate_through=date(2026, 6, 29)
        )


def test_join_rescales_tail_only_and_never_rewrites_or_duplicates_old_rows():
    fresh = canonical_from_facts(bars(), [], security_sid=S, coordinate_through=date(2026, 6, 29))
    old = fresh.iloc[:3].copy()
    for key in ("open", "high", "low", "close"):
        old[f"{key}_provider_split_normalized"] *= 2
    old["volume_provider_split_normalized"] /= 2
    before = old.copy(deep=True)
    result = append_verified_listing(
        old, fresh, security_by_listing={str(L): str(S)}, source=str(L), target=str(L)
    )
    pd.testing.assert_frame_equal(old, before)
    pd.testing.assert_frame_equal(
        result.iloc[:3].reset_index(drop=True), before.reset_index(drop=True)
    )
    assert len(result) == 5
    assert np.allclose(result.close_provider_split_normalized, 20)
    assert np.allclose(result.close_as_traded, 10)
    assert np.allclose(result.volume_provider_split_normalized, 50)
    assert (
        len(
            append_verified_listing(
                result, fresh, security_by_listing={str(L): str(S)}, source=str(L), target=str(L)
            )
        )
        == 5
    )


def test_wrong_price_basis_and_missing_cash_day_rejected():
    from dataclasses import replace

    with pytest.raises(ValueError, match="wrong_price_basis"):
        canonical_from_facts(
            [replace(bars()[0], price_basis="as_traded")],
            [],
            security_sid=S,
            coordinate_through=date(2026, 6, 29),
        )
    with pytest.raises(ValueError, match="cash_action_missing_price_day"):
        canonical_from_facts(
            bars(),
            [CorporateAction(L, "div:2", "cash_dividend", date(2026, 6, 30), Decimal(1), "USD")],
            security_sid=S,
            coordinate_through=date(2026, 6, 30),
        )


def test_canonical_fact_replay_satisfies_publication_provenance(tmp_path):
    from datetime import UTC, datetime

    from style_rotation.data.revision.contracts import publish_dataset_revision
    from style_rotation.data.revision.quality import assess_dataset_revision

    frame = canonical_from_facts(
        bars(),
        [],
        security_sid=S,
        coordinate_through=date(2026, 6, 29),
        source_as_of_at=datetime(2026, 6, 30, tzinfo=UTC),
        source_fingerprint="a" * 64,
    )
    manifest = publish_dataset_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="market_daily_bar",
        domain="market_daily_bar",
        subject_identity="listing_sid",
        time_axis="session_date",
        frame=frame.set_index(["listing_sid", "session_date"]),
        generation_fingerprint="b" * 64,
        schema_fingerprint="c" * 64,
        cleaning_version_fingerprint="d" * 64,
        source_identity_by_subject={str(L): ("a" * 64,)},
    )
    assert assess_dataset_revision(manifest=manifest, frame=frame).blocker_count == 0
    broken = frame.copy()
    broken.loc[0, "source_as_of_at"] = None
    assert assess_dataset_revision(manifest=manifest, frame=broken).blocker_count > 0
