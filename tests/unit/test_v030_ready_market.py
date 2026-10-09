from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
import pytest

from style_rotation.data import ready_market
from style_rotation.data.asset_adoption import market_facts_equal
from style_rotation.data.revision import contracts
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.unified import AssetDataReference, UnifiedAssetData
from tests.unit.test_v030_security_history import KNOWN, L, S, frame


def reference():
    part = AssetDataReference(S, L, "market_daily_bar", UUID(int=8), "a" * 64, KNOWN)
    return SecurityHistoryReference(S, date(2026, 9, 29), KNOWN, (part,), ())


def test_ready_identity_ignores_request_window_but_tracks_source_changes():
    ref = reference()
    assert ready_market.key_for(ref) == ready_market.key_for(
        replace(ref, as_of=date(2026, 9, 24), knowledge_cutoff=KNOWN + timedelta(days=1))
    )
    changed = replace(ref, parts=(replace(ref.parts[0], dataset_revision_id=UUID(int=9)),))
    assert ready_market.key_for(ref) != ready_market.key_for(changed)


def test_consumer_missing_ready_never_builds_or_collects(tmp_path, monkeypatch):
    service = UnifiedAssetData(None, tmp_path)

    def forbidden(*args, **kw):
        pytest.fail("consumer assembled history")

    monkeypatch.setattr(service, "_read_source_history", forbidden)
    monkeypatch.setattr("style_rotation.data.security_history.read_security_history", forbidden)
    with pytest.raises(LookupError, match="not_ready"):
        service.read_security(reference())
    assert list(tmp_path.iterdir()) == []


def test_ready_reader_passes_range_and_projection_to_pruning_reader(monkeypatch):
    ref = reference()
    doc = dict(
        dataset_revision_id=str(UUID(int=9)),
        revision_fingerprint="a" * 64,
        coverage_start="2026-09-20",
        coverage_end="2026-09-26",
        columns=list(frame().columns),
    )
    monkeypatch.setattr(ready_market, "ready_document", lambda *args: doc)
    observed = []

    def read(**kwargs):
        observed.append(kwargs["request"])
        result = frame()
        result = result.loc[result.session_date.dt.date >= kwargs["request"].start]
        result = result.loc[result.session_date.dt.date <= kwargs["request"].end]
        return SimpleNamespace(frame=result)

    service = SimpleNamespace(data_root=None, reader=SimpleNamespace(read=read))
    result = ready_market.read_ready(
        service,
        ref,
        start=date(2026, 9, 23),
        end=date(2026, 9, 24),
        columns=("session_date", "close_adj"),
    )
    assert len(result) == 2 and list(result) == ["session_date", "close_adj"]
    assert observed[0].start == date(2026, 9, 23)
    assert observed[0].end == date(2026, 9, 24)
    assert "security_sid" in observed[0].columns


def test_only_changed_year_is_encoded_and_prior_partition_is_reused(tmp_path, monkeypatch):
    values = pd.concat(
        [frame(start="2025-12-30", periods=2), frame(start="2026-01-02", periods=3)],
        ignore_index=True,
    )

    def publish(value, key, parent=None):
        return contracts.publish_dataset_revision(
            object_root=tmp_path / "objects",
            manifest_root=tmp_path / "manifests",
            dataset_key="test.market",
            domain="market_daily_bar",
            subject_identity="listing_sid",
            time_axis="session_date",
            frame=value.set_index(["listing_sid", "session_date"]),
            generation_fingerprint=key * 64,
            schema_fingerprint="a" * 64,
            cleaning_version_fingerprint="b" * 64,
            source_identity_by_subject={str(L): ("c" * 64,)},
            parent=parent,
            reuse_unchanged_partitions=True,
        )

    first = publish(values, "a")
    original = contracts._temporary_parquet
    calls = []

    def encoded(value, root):
        calls.append(len(value))
        return original(value, root)

    monkeypatch.setattr(contracts, "_temporary_parquet", encoded)
    changed = values.copy()
    changed.loc[changed.session_date.dt.year == 2026, "close_adj"] += 1
    second = publish(changed, "d", first)
    assert calls == [3]
    assert second.partitions[0] == first.partitions[0]
    calls.clear()
    publish(changed, "e", second)
    assert calls == []
    assert not list((tmp_path / "manifests").glob("*.tmp"))


def test_volume_and_corporate_action_changes_are_not_discarded():
    left = frame()
    assert market_facts_equal(left, left.copy())
    for column in ("close_as_traded", "cash_dividend", "volume_provider_split_normalized"):
        changed = left.copy()
        changed.loc[0, column] += 1
        assert not market_facts_equal(left, changed)


def test_outside_asset_coverage_is_empty_without_full_history_read(monkeypatch):
    monkeypatch.setattr(
        ready_market,
        "ready_document",
        lambda *args: dict(
            coverage_start="2020-01-01",
            coverage_end="2020-01-31",
            columns=["security_sid", "session_date", "close_adj"],
        ),
    )
    service = SimpleNamespace(reader=None)
    result = ready_market.read_ready(service, reference(), start=date(2026, 1, 1))
    assert result.empty and str(result.session_date.dtype).startswith("datetime64")


def test_missing_ready_marker_can_be_atomically_recreated(tmp_path):
    path = tmp_path / "index" / "marker.json"
    ready_market._atomic_json(path, {"complete": True})
    assert path.read_text() == '{"complete": true}'
    assert not list(path.parent.glob("*.tmp"))
