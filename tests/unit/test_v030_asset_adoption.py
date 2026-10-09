from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from style_rotation.data.ingestion import research


def test_compatibility_never_repeats_admission_even_when_it_fails(monkeypatch):
    publish = Mock(return_value={"status": "already_current"})
    admit = Mock()
    members = Mock(return_value={"status": "unchanged"})
    monkeypatch.setattr(
        "style_rotation.data.ingestion.fixed_membership.publish_fixed_membership_head", members
    )
    monkeypatch.setattr(research, "_publish_compatibility_tail", publish)
    monkeypatch.setattr("style_rotation.data.asset_adoption.adopt_market_revision", admit)
    engine = SimpleNamespace(url=SimpleNamespace(database="style_rotation_v030_candidate"))
    assert (
        research.publish_research_tail(engine, Path("data"), "us_etf_exact20")["status"]
        == "already_current"
    )
    publish.side_effect = ValueError("membership_needs_review")
    with pytest.raises(ValueError, match="membership_needs_review"):
        research.publish_research_tail(engine, Path("data"), "us_etf_exact20")
    admit.assert_not_called()
    members.assert_called_once()


def test_one_independent_admission_owns_price_status_recovery(monkeypatch):
    pool = SimpleNamespace(binding=lambda _: SimpleNamespace(dataset_revision_id="revision"))
    monkeypatch.setattr(
        research, "AssetPoolService", lambda _: SimpleNamespace(resolve=lambda **kw: pool)
    )
    methods = []
    for path in (
        "asset_adoption.adopt_market_revision",
        "asset_status.adopt_status_pool",
        "status_recovery.recover_available_quarantines",
    ):
        method = Mock(return_value={"ok": True})
        monkeypatch.setattr("style_rotation.data." + path, method)
        methods.append(method)
    monkeypatch.setattr("style_rotation.data.unified.UnifiedAssetData", lambda *a, **kw: object())
    research.admit_shared_assets(object(), Path("data"), "us_etf_exact20")
    for method in methods:
        method.assert_called_once()
