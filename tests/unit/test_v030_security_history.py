from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pandas as pd
import pytest

from style_rotation.data.ingestion.historical_prices import canonical_from_facts
from style_rotation.data.ingestion.repository import MarketBar
from style_rotation.data.market_history import extend_listing_history
from style_rotation.data.security_history import (
    IdentityEvidence,
    SecurityHistoryReference,
    combine_security_history,
)
from style_rotation.data.unified import AssetDataReference

S, L, A, B = (UUID(int=i) for i in range(1, 5))
KNOWN = datetime(2026, 9, 30, tzinfo=UTC)


def frame(sid=S, listing=L, start="2026-09-20", periods=7):
    bars = [
        MarketBar(
            listing,
            d.date(),
            "provider_split_normalized",
            "USD",
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(10),
            Decimal(100),
        )
        for d in pd.date_range(start, periods=periods)
    ]
    return canonical_from_facts(bars, [], security_sid=sid, coordinate_through=date(2026, 9, 29))


def test_rolling_window_keeps_earlier_history_and_returns():
    old = frame(periods=5)
    fresh = frame(start="2026-09-22", periods=7)
    original = old.copy(deep=True)
    result = extend_listing_history(old, fresh)
    assert len(result) == 9 and result.session_date.min() == old.session_date.min()
    pd.testing.assert_frame_equal(old, original)
    assert result.close_adj.iloc[:5].tolist() == old.close_adj.tolist()
    assert len(extend_listing_history(result, fresh)) == len(result)
    bad = fresh.copy()
    bad["close_as_traded"] = 11
    with pytest.raises(ValueError, match="prices_differ"):
        extend_listing_history(old, bad)


def test_identity_bridge_requires_reviewed_evidence_and_preserves_source_identity():
    old, new = frame(periods=5), frame(A, B, start="2026-09-22", periods=7)
    parts = (
        AssetDataReference(S, L, "market_daily_bar", UUID(int=5), "old", KNOWN),
        AssetDataReference(A, B, "market_daily_bar", UUID(int=6), "new", KNOWN),
    )
    evidence = IdentityEvidence(A, S, date(2026, 9, 21), KNOWN, UUID(int=7), "evidence-hash")
    ref = SecurityHistoryReference(S, date(2026, 9, 29), KNOWN, parts, (evidence,))
    result = combine_security_history(ref, [old, new])
    assert len(result) == 9 and set(result.security_sid) == {str(S)}
    assert result.source_security_sid.iloc[-1] == str(A)
    assert result.source_dataset_revision_id.iloc[-1] == str(UUID(int=6))
    with pytest.raises(ValueError, match="unreviewed"):
        combine_security_history(replace(ref, identities=()), [old, new])
    with pytest.raises(ValueError, match="unreviewed"):
        combine_security_history(
            replace(ref, identities=(replace(evidence, effective_from=date(2026, 10, 1)),)),
            [old, new],
        )
    bad = new.copy()
    bad["close_as_traded"] = 20
    with pytest.raises(ValueError, match="prices_differ"):
        combine_security_history(ref, [old, bad])


def test_revision_parts_cannot_silently_fill_old_internal_gaps():
    old = frame(periods=6).drop(index=3)
    fresh = frame(start="2026-09-22", periods=7)
    with pytest.raises(ValueError, match="historical_correction"):
        extend_listing_history(old, fresh)


def test_pinned_listing_reference_reads_rolling_ancestry_before_slicing():
    from pathlib import Path
    from types import SimpleNamespace

    from style_rotation.data.unified import AssetHistoryPart, UnifiedAssetData

    old, fresh = frame(periods=5), frame(start="2026-09-22", periods=7)
    old_id, new_id = UUID(int=8), UUID(int=9)
    payloads = {old_id: old, new_id: fresh}
    svc = object.__new__(UnifiedAssetData)
    svc.historical_assembly = True  # Explicit maintenance/legacy reconstruction.
    svc.data_root = Path("unused")
    svc.reader = SimpleNamespace(
        read=lambda **kw: SimpleNamespace(frame=payloads[kw["dataset_revision_id"]].copy())
    )
    pinned = AssetDataReference(
        S, L, "market_daily_bar", new_id, "new", KNOWN, (AssetHistoryPart(old_id, "old", KNOWN),)
    )
    result = svc.read(pinned, start=date(2026, 9, 23), end=date(2026, 9, 28))
    assert result.session_date.min().date() == date(2026, 9, 23)
    assert result.session_date.max().date() == date(2026, 9, 28)
    assert len(result) == 6
    assert result.source_dataset_revision_id.iloc[0] == str(old_id)
    assert result.source_dataset_revision_id.iloc[-1] == str(new_id)
    assert len(svc.read(replace(pinned, dataset_revision_id=old_id, history=()))) == 5


def test_reviewed_transfer_uses_previous_session_anchor_without_inventing_prices():
    from style_rotation.data.security_history import ListingTransitionEvidence

    known = datetime(2026, 10, 7, tzinfo=UTC)
    old = frame(start="2026-09-20", periods=5)
    new = frame(S, B, start="2026-09-24", periods=2)
    parts = (
        AssetDataReference(S, L, "market_daily_bar", UUID(int=5), "old", known),
        AssetDataReference(S, B, "market_daily_bar", UUID(int=6), "new", known),
    )
    transfer = ListingTransitionEvidence(L, B, date(2026, 9, 25), known, UUID(int=7), "official")
    ref = SecurityHistoryReference(S, date(2026, 9, 25), known, parts, (), (transfer,))
    result = combine_security_history(ref, [old, new])
    assert len(result) == 6
    assert result.trading_listing_sid.iloc[-2:].tolist() == [str(L), str(B)]
    assert result.close_adj.tolist() == [1.0] * 6
    with pytest.raises(ValueError, match="insufficient_overlap"):
        combine_security_history(replace(ref, listing_transitions=()), [old, new])
    with pytest.raises(ValueError, match="anchor_missing"):
        combine_security_history(ref, [old, new.iloc[1:].copy()])
    bad = new.copy()
    bad.loc[bad.index[0], "close_as_traded"] = 12
    with pytest.raises(ValueError, match="prices_differ"):
        combine_security_history(ref, [old, bad])
    bad = new.copy()
    bad.loc[bad.index[0], "cash_dividend"] = 1
    with pytest.raises(ValueError, match="action_differs"):
        combine_security_history(ref, [old, bad])
