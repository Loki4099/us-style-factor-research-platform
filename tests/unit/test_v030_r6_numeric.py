from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from scripts.refresh_v024_production_asset_pool import _rebase_publication_window
from style_rotation.data.market_correction import reconcile_volume_revision
from style_rotation.data.market_numeric import numeric_equal
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.reviewed_actions import EVENTS, correct_canonical_actions


@pytest.mark.parametrize(
    "field,a,b",
    [
        ("close_as_traded", 598.11000824, 598.1100082397461),
        ("close_as_traded", 224.780006409, 224.7800064086914),
        ("volume_provider_split_normalized", 146147599.99999318, 146147600),
        ("cash_dividend", 2.31999999999993, 2.32),
        ("split_ratio", 5, np.nextafter(5.0, 6.0)),
    ],
)
def test_representation_noise(field, a, b):
    assert numeric_equal(field, [a], [b])


@pytest.mark.parametrize(
    "field,a,b",
    [
        ("close_as_traded", 598.11, 598.110001),
        ("volume_provider_split_normalized", 146147600, 146147601),
        ("volume_provider_split_normalized", 6443800, 6510500),
        ("cash_dividend", 0, 1e-15),
        ("cash_dividend", 0.0668, 0.334),
        ("capital_gain_distribution", 1, 1.000001),
        ("split_ratio", 5, 4.999913532),
        ("split_ratio", 9.795073139, 9.795076135),
        ("close_as_traded", np.nan, np.nan),
        ("volume", np.inf, np.inf),
    ],
)
def test_real_changes_and_invalids_not_hidden(field, a, b):
    assert not numeric_equal(field, [a], [b])


def panel():
    f = pd.DataFrame(
        dict(
            listing_sid="l",
            security_sid="s",
            currency="USD",
            session_date=pd.date_range("2026-01-01", periods=6),
            close_as_traded=[10.0, 11, 12, 13, 14, 15],
            volume_provider_split_normalized=100.0,
            cash_dividend=[0, 0, 0.5, 0, 0, 0],
            capital_gain_distribution=0.0,
            split_ratio=0.0,
            source_row_fingerprint="a" * 64,
            source_as_of_at=datetime(2026, 1, 8, tzinfo=UTC),
        )
    )
    for k in ["open", "high", "low", "close"]:
        f[k + "_provider_split_normalized"] = f.close_as_traded
    return build_total_return_panel(f.set_index(["listing_sid", "session_date"])).reset_index()


def test_window_preserves_event_without_realizing_base_return():
    f = panel().iloc[2:].set_index(["listing_sid", "session_date"])
    r = _rebase_publication_window(f)
    assert r.cash_dividend.iloc[0] == 0.5
    assert r.close_adj.iloc[0] == 1
    assert np.isnan(r.period_return.iloc[0])
    assert r.period_return.iloc[1] == pytest.approx(13 / 12 - 1)


def test_volume_revision_keeps_prefix_prices_and_real_changes_then_is_idempotent():
    old = panel().iloc[:5].copy()
    fresh = panel().iloc[1:].copy()
    fresh.loc[fresh.index[1], "volume_provider_split_normalized"] = 125
    corrected = reconcile_volume_revision(old, fresh)
    assert len(corrected) == 6
    assert corrected.volume_provider_split_normalized.iloc[2] == 125
    assert corrected.volume_provider_split_normalized.iloc[0] == 100
    np.testing.assert_array_equal(corrected.close_adj.iloc[:5], old.close_adj)
    assert reconcile_volume_revision(corrected, fresh) is None
    assert old.volume_provider_split_normalized.iloc[2] == 100


@pytest.mark.parametrize("field", ["close_as_traded", "cash_dividend", "split_ratio", "high_adj"])
def test_partial_material_nonvolume_revision_blocked(field):
    old = panel()
    fresh = old.iloc[1:].copy()
    fresh.loc[fresh.index[1], field] += 0.01
    with pytest.raises(ValueError, match="complete_correction"):
        reconcile_volume_revision(old, fresh)


@pytest.mark.parametrize("event", [e for e in EVENTS if e["kind"] == "split"])
def test_official_events_use_one_coordinate_cleaner(event):
    f = panel().iloc[:3].copy()
    f.listing_sid = event["listing"]
    day = event["session"]
    observed = event["value"] * (1 - 1e-6)
    f.session_date = pd.to_datetime(
        [str((pd.Timestamp(day) - pd.Timedelta(days=1)).date()), day, "2025-06-24"]
    )
    f.split_ratio = [0, observed, 0]
    f.cash_dividend = 0.0
    for k in ["open", "high", "low", "close"]:
        f.loc[f.index[1:], k + "_provider_split_normalized"] *= observed
    f.loc[f.index[1:], "volume_provider_split_normalized"] /= observed
    r, changed = correct_canonical_actions(f)
    assert changed and r.split_ratio.iloc[1] == event["value"]
    assert r.close_provider_split_normalized.iloc[1] == pytest.approx(11 * event["value"])
    assert r.volume_provider_split_normalized.iloc[1] == pytest.approx(100 / event["value"])
    if event["listing"].startswith("33f"):
        assert r.cash_dividend.iloc[2] == pytest.approx(0.334)
    replay, _ = correct_canonical_actions(f)
    pd.testing.assert_frame_equal(r, replay)
    again, changed = correct_canonical_actions(r)
    assert not changed
    pd.testing.assert_frame_equal(
        r.drop(columns="source_row_fingerprint"), again.drop(columns="source_row_fingerprint")
    )
    wrong = f.copy()
    wrong.loc[wrong.index[1], "split_ratio"] = 0
    with pytest.raises(ValueError, match="missing_provider_coordinate"):
        correct_canonical_actions(wrong)
    wrong = f.copy()
    wrong.listing_sid = "unrelated"
    r, changed = correct_canonical_actions(wrong)
    assert not changed


def test_corrected_history_passes_canonical_quality_and_keeps_both_sources(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    import style_rotation.data.baseline as baseline
    import style_rotation.data.ingestion.research as research
    from style_rotation.data.market_correction import publish_correction

    calls = {}

    class Repository:
        def __init__(self, engine):
            pass

        def publish_dataset_revision(self, manifest, **kwargs):
            calls.update(kwargs)
            calls["rows"] = manifest.row_count
            return uuid4()

        def record_dataset_assessment(self, assessment):
            calls["quality"] = assessment

    monkeypatch.setattr(baseline, "V024BaselineRepository", Repository)
    monkeypatch.setattr(research, "register_location", lambda *args: None)
    old = panel().iloc[:5]
    fresh = panel().iloc[1:].copy()
    fresh.loc[fresh.index[1], "volume_provider_split_normalized"] = 125
    frame = reconcile_volume_revision(old, fresh)
    frame["listing_sid"] = "11111111-1111-4111-8111-111111111111"
    frame["security_sid"] = "22222222-2222-4222-8222-222222222222"
    old_id, new_id = uuid4(), uuid4()
    known = datetime(2026, 1, 8, tzinfo=UTC)
    ref = SimpleNamespace(
        listing_sid=frame.listing_sid.iloc[0],
        dataset_revision_id=old_id,
        revision_fingerprint="a" * 64,
        knowledge_cutoff_at=known,
    )
    source = dict(
        dataset_revision_id=new_id,
        revision_fingerprint="b" * 64,
        dataset_key="market_daily_bar",
        schema_fingerprint="c" * 64,
        knowledge_cutoff_at=known,
    )
    publish_correction(
        SimpleNamespace(engine=None, data_root=tmp_path),
        frame,
        ref,
        source,
        ["verified_provider_volume_revision"],
    )
    assert calls["rows"] == 6
    assert calls["quality"].blocker_count == 0
    assert len(calls["inputs"]) == 2
