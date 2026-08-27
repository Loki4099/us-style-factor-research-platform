from pathlib import Path

import pytest

from style_rotation.data.etf.manifest import EXACT_20_SYMBOLS, load_exact20_etf_manifest
from style_rotation.v023.etf_wp0_preflight import (
    LEGACY_ETF_SYMBOLS,
    planned_exact20_publications,
    validate_legacy_etf_baseline,
)


def test_exact20_manifest_freezes_identity_and_order() -> None:
    manifest = load_exact20_etf_manifest(Path("v0.23/manifests/us_etf_exact20_v1.json"))
    assert tuple(member.symbol for member in manifest.members) == EXACT_20_SYMBOLS
    assert len(manifest.fingerprint) == 64
    assert all(member.currency == "USD" for member in manifest.members)
    assert all(member.termination_date is None for member in manifest.members)
    assert {member.venue_mic for member in manifest.members} == {"ARCX", "XNAS"}


def test_legacy_baseline_validation_fails_closed() -> None:
    row = {
        "status": "published",
        "coverage_start": "2004-12-31",
        "coverage_end": "2026-06-30",
        "row_count": 27_035,
        "semantic_fingerprint": "a" * 64,
        "content_hash": "b" * 64,
    }
    validate_legacy_etf_baseline(row, set(LEGACY_ETF_SYMBOLS))
    with pytest.raises(ValueError, match="exact legacy five"):
        validate_legacy_etf_baseline(row, {"SPY"})


def test_wp0_reserves_append_only_release_without_old_aliases() -> None:
    plan = planned_exact20_publications()
    assert plan["asset_registry"]["catalog_version"] == "0.23.4"
    assert plan["canonical_dataset"]["key"] == "us_etf_daily_market_exact20"
    serialized = repr(plan)
    assert "us_etf_daily_market_frozen_v6_baseline" not in serialized
    assert "0.22.4" not in serialized
