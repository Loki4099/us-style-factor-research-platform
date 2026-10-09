from datetime import date, timedelta
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd
import pytest

from style_rotation.data.market_correction import reconcile_volume_revision
from style_rotation.data.market_history import extend_listing_history
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.retirement import confined
from style_rotation.experiment.signal_dates import reference_valuation_end
from style_rotation.product.signal_inputs import frame_facts
from tests.unit.test_v030_r6_numeric import panel


def split_case():
    frame = panel()
    old, fresh = frame.iloc[:5].copy(), frame.iloc[1:].copy()
    for name in ["open", "high", "low", "close"]:
        fresh[name + "_provider_split_normalized"] *= 0.5
    fresh["volume_provider_split_normalized"] *= 2
    fresh["cash_dividend"] *= 0.5
    fresh.loc[fresh.index[-1], "split_ratio"] = 2.0
    fresh.loc[fresh.index[-1], "close_as_traded"] *= 0.5
    fresh = build_total_return_panel(fresh.set_index(["listing_sid", "session_date"])).reset_index()
    return old, fresh


def test_legal_new_split_is_not_a_historical_cash_revision():
    old, fresh = split_case()
    assert reconcile_volume_revision(old, fresh) is None
    joined = extend_listing_history(old, fresh)
    np.testing.assert_allclose(joined.close_adj.iloc[:5], old.close_adj)
    assert len(joined) == 6


def test_genuine_distribution_conflict_still_rejected():
    old, fresh = split_case()
    fresh.loc[fresh.cash_dividend.gt(0), "cash_dividend"] += 0.001
    with pytest.raises(ValueError, match="complete_correction"):
        reconcile_volume_revision(old, fresh)


def test_signal_hash_ignores_future_append_but_not_past_revision():
    frame = panel()
    day = frame.session_date.iloc[3].date()
    base = frame_facts(frame.iloc[:4], day)
    assert base == frame_facts(frame, day)
    changed = frame.copy()
    changed.loc[2, "volume_provider_split_normalized"] += 1
    assert base != frame_facts(changed, day)
    changed = frame.copy()
    changed["source_as_of_at"] += timedelta(days=1)
    assert base == frame_facts(changed, day)


def test_weekly_reference_supports_valuation_until_next_signal():
    assert reference_valuation_end(date(2026, 10, 2), date(2026, 10, 5), "US", ["weekly"]) == date(
        2026, 10, 5
    )
    assert reference_valuation_end(date(2026, 10, 2), date(2026, 10, 9), "US", ["weekly"]) == date(
        2026, 10, 8
    )
    assert reference_valuation_end(date(2026, 10, 2), date(2026, 10, 5), "US", ["daily"]) < date(
        2026, 10, 5
    )


def test_retirement_cannot_escape_root(tmp_path):
    with pytest.raises(ValueError, match="outside_owned_root"):
        confined(tmp_path, "../other")
    assert confined(tmp_path, "objects/a") == tmp_path / "objects/a"


def test_price_publication_preserves_independent_roles(monkeypatch):
    import style_rotation.data.reference_publication as m

    existing = NS(
        dataset_role="implied_volatility",
        data_category="daily_reference_market_observation",
        dataset_key="reference_market_daily",
        dataset_revision_id="vix",
        quality_assessment_id="passed",
    )
    pool = NS(
        list_active=lambda: [NS(profile="production_current", activation_channel="p")],
        resolve=lambda **kw: NS(bindings=[existing]),
    )
    monkeypatch.setattr(m, "AssetPoolService", lambda _: pool)
    market = NS(dataset_role="valuation_market")
    result = m.preserve_references(None, "p", [market])
    assert result[0] is market and result[1].dataset_revision_id == "vix"


def test_signal_dependencies_decode_canonical_uuid_and_keep_causal_fallback(monkeypatch):
    from uuid import uuid4

    import style_rotation.product.run_revision as revisions
    import style_rotation.product.signal_inputs as m

    rid = str(uuid4())
    fallback = {"$datetime": "2026-10-03T04:00:00.000000Z"}
    doc = dict(
        prices=[],
        status=[],
        members=[],
        compatibility=[
            dict(
                knowledge_cutoff_at=fallback,
                bindings=[
                    dict(
                        dataset_role="calendar",
                        data_category="calendar",
                        dataset_revision_id={"$uuid": rid},
                        revision_fingerprint="abc",
                    )
                ],
            )
        ],
    )
    monkeypatch.setattr(
        revisions, "candidate_inputs", lambda *a, **kw: __import__("copy").deepcopy(doc)
    )
    monkeypatch.setattr(m, "load_projection_batch", lambda *a: {})
    observed = []
    monkeypatch.setattr(
        m,
        "_reference",
        lambda engine, revision, fingerprint, day: (
            observed.append((revision, fingerprint)) or dict(digest="facts")
        ),
    )
    result = m.signal_candidate_inputs(None, configuration={}, through=date(2026, 10, 2))
    assert observed == [(rid, '"abc"')]
    assert result["compatibility"][0]["knowledge_cutoff_at"] == fallback
    result = m.signal_candidate_inputs(
        None,
        configuration={"framework_selection": {"schema_version": "v0.26.framework_experiment.v1"}},
        through=date(2026, 10, 2),
    )
    assert "knowledge_cutoff_at" not in result["compatibility"][0]


def test_known_time_changes_are_not_ignored():
    frame = panel()
    frame["known_at"] = pd.to_datetime(frame.session_date, utc=True)
    day = frame.session_date.iloc[3].date()
    changed = frame.copy()
    changed.loc[changed.index[1], "known_at"] += timedelta(hours=1)
    assert frame_facts(frame, day) != frame_facts(changed, day)


def test_signal_projection_missing_never_computes_in_consumer(monkeypatch):
    from unittest.mock import MagicMock

    import style_rotation.product.signal_inputs as m

    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.first.return_value = None
    compute = MagicMock()
    with pytest.raises(LookupError, match="signal_fact_projection_not_ready"):
        m.projected_facts(engine, "reference", ("r",), date(2026, 10, 2), compute)
    compute.assert_not_called()


@pytest.mark.parametrize("corrupt", [False, True])
def test_retirement_preserves_shared_files_and_checks_archive_before_delete(
    tmp_path, monkeypatch, corrupt
):
    import hashlib
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    import style_rotation.data.retirement as m

    shared, obsolete = tmp_path / "shared", tmp_path / "old"
    shared.write_bytes(b"current")
    obsolete.write_bytes(b"superseded")
    files = [(p, hashlib.sha256(p.read_bytes()).hexdigest()) for p in (shared, obsolete)]
    monkeypatch.setattr(
        m, "inventory", lambda *a: ({"current"}, {shared}, [dict(revision="old", files=files)])
    )
    connection = MagicMock()
    connection.scalar.side_effect = lambda sql, *a, **kw: "pg_try_advisory_lock" in str(sql)
    connection.execute.return_value.mappings.return_value.all.return_value = []
    engine = NS(connect=lambda: nullcontext(connection), begin=lambda: nullcontext(connection))
    blobs = {}

    def put(payload):
        key = hashlib.sha256(payload).hexdigest()
        blobs[key] = payload
        return NS(content_hash=key)

    store = NS(
        put=put,
        read=lambda key: b"corrupt" if corrupt else blobs[key],
        uri=lambda key: "lake:" + key,
    )
    if corrupt:
        with pytest.raises(ValueError, match="archive_readback_failed"):
            m.retire(engine, tmp_path, store, apply=True)
        assert obsolete.exists()
    else:
        result = m.retire(engine, tmp_path, store, apply=True)
        assert result["retired"] == 1 and result["removed_files"] == 1
        assert not obsolete.exists()
    assert shared.read_bytes() == b"current"


@pytest.mark.parametrize("missing,source_listing", [(False, "l"), (True, "l"), (True, "resolved")])
def test_exited_holding_keeps_asset_head_maintenance(
    tmp_path, monkeypatch, missing, source_listing
):
    from unittest.mock import MagicMock

    import style_rotation.data.asset_adoption as adoption
    import style_rotation.data.ingestion.historical_continuation as m
    import style_rotation.data.ingestion.lake as lake
    import style_rotation.data.market_correction as correction
    import style_rotation.data.unified as u

    full = panel()
    from style_rotation.data.baseline import ResearchAssetStateRow

    state = ResearchAssetStateRow(
        listing_sid="l",
        security_sid="s",
        effective_from=date(2026, 1, 1),
        effective_to=date(2026, 1, 7),
        has_usable_market_data=True,
        is_tradable=True,
        is_member=False,
        valuation_state=None,
        reason_codes=(),
    )
    ref = NS(security_sid="s", dataset_revision_id="old")
    asset = NS(
        reference=lambda *a: ref, read=lambda *a: full.iloc[:-1].copy() if missing else full.copy()
    )
    monkeypatch.setattr(u, "UnifiedAssetData", lambda *a, **kw: asset)
    acquire = MagicMock(
        return_value=(
            full.iloc[1:].copy().assign(listing_sid=source_listing),
            NS(input_fingerprint="raw"),
        )
    )
    monkeypatch.setattr(m, "automatic_holding_prices", acquire)
    monkeypatch.setattr(lake, "DockerVolumeBlobStore", lambda: None)
    publish = MagicMock(return_value="new")
    adopt = MagicMock()
    monkeypatch.setattr(correction, "publish_correction", publish)
    monkeypatch.setattr(adoption, "adopt_market_revision", adopt)
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.one.return_value = {}
    connection.scalar.return_value = "s"
    result = m.maintain_asset_continuation(
        engine,
        tmp_path,
        NS(coverage_end=date(2026, 1, 5)),
        NS(coverage_end=date(2026, 1, 6)),
        dict(states=[state], sessions=[date(2026, 1, 6)]),
    )
    assert result["holding_assets_updated"] == int(missing)
    assert acquire.call_count == int(missing) and adopt.call_count == int(missing)
    if missing:
        actual = publish.call_args.args[1]
        assert actual.session_date.max().date() == date(2026, 1, 6)
        np.testing.assert_allclose(actual.close_adj, full.close_adj)
