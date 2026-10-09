"""Read-only R5 checks against recorded candidate evidence; no acquisition/publication."""

import json
import os
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_adoption import market_coordinates_equal
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.revision.contracts import load_dataset_revision_manifest
from style_rotation.data.revision.reader import DatasetReadRequest
from style_rotation.data.vix_binding import _reuse_vix_facts
from style_rotation.experiment.compatibility_dependencies import compatibility_dependencies
from style_rotation.product.run_revision import _configured_scope, candidate_inputs

pytestmark = pytest.mark.integration


@pytest.fixture
def db():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    e = create_engine(
        cfg["database_url"],
        hide_parameters=True,
        connect_args={"connect_timeout": 10, "options": "-c default_transaction_read_only=on"},
    )
    assert e.url.database == "style_rotation_v030_candidate"
    try:
        yield e, Path(cfg["output_root"]) / "asset-data"
    finally:
        e.dispose()


def test_vix_real_accepted_version_reused_after_observation_time_change(db):
    e, root = db
    pools = AssetPoolService(e)
    pool = pools.resolve(
        profile="production_current", activation_channel="production_us_stock_sp500_current"
    )
    b = pool.binding("implied_volatility")
    with e.connect() as c:
        uri = c.scalar(
            text(
                "SELECT manifest_uri FROM data.dataset_object_locator WHERE dataset_revision_id=:id"
            ),
            dict(id=b.dataset_revision_id),
        )
    manifest = load_dataset_revision_manifest(root / uri)
    frame = pools._dataset_reader.read(
        dataset_revision_id=b.dataset_revision_id,
        revision_fingerprint=b.revision_fingerprint,
        data_root=root,
    ).frame
    frame["source_as_of_at"] = pd.to_datetime(frame.source_as_of_at) + pd.Timedelta(days=1)
    result = _reuse_vix_facts(e, root, ("production_current",), manifest, frame)
    assert result and result["dataset_revision_id"] == str(b.dataset_revision_id)
    frame.loc[0, "close_reference"] += 0.01
    assert _reuse_vix_facts(e, root, ("production_current",), manifest, frame) is None


def test_ridge_real_configuration_omits_vix_and_ignores_only_unrelated_change(db):
    e, _ = db
    with e.connect() as c:
        config = c.scalar(
            text(
                "SELECT resolved_configuration FROM product.product_version "
                "WHERE product_version_id=:id"
            ),
            dict(id=UUID("f24fb38e-c589-539b-b560-04346d8549f1")),
        )
    from style_rotation.product.execution_binding import execution_configuration

    config = execution_configuration(e, UUID("f24fb38e-c589-539b-b560-04346d8549f1"), config)
    channels, securities, universes, links, roles = _configured_scope(e, config)
    channel = next(iter(channels))
    assert "implied_volatility" not in roles[channel]
    assert {"calendar", "benchmark_market", "equal_weight_benchmark"} <= roles[channel]
    pool = AssetPoolService(e).resolve(profile="research_backtest", activation_channel=channel)
    before = compatibility_dependencies(pool, securities=securities, roles=roles[channel])
    after = replace(
        pool,
        knowledge_cutoff_at=pool.knowledge_cutoff_at + timedelta(days=1),
        bindings=tuple(
            replace(b, dataset_revision_id=uuid4()) if b.dataset_role == "implied_volatility" else b
            for b in pool.bindings
        ),
    )
    assert compatibility_dependencies(after, securities=securities, roles=roles[channel]) == before
    after = replace(
        pool,
        bindings=tuple(
            replace(b, dataset_revision_id=uuid4()) if b.dataset_role == "benchmark_market" else b
            for b in pool.bindings
        ),
    )
    assert compatibility_dependencies(after, securities=securities, roles=roles[channel]) != before
    identity = candidate_inputs(e, unified=True, configuration=config)
    assert identity["policy"] == "candidate_scoped_inputs_v6_actual_dependencies"
    assert identity["scope"] and identity["members"]


def test_pgr_recorded_rolling_window_is_coordinate_only(db):
    from style_rotation.data.ready_market import read_ready
    from style_rotation.data.security_history import SecurityHistoryReference
    from style_rotation.data.unified import UnifiedAssetData

    e, root = db
    service = UnifiedAssetData(e, root, historical_assembly=True)
    listing = UUID("004f0539-e292-501c-a9c4-4701348bfd9e")
    ref = service.reference(
        listing, "market_daily_bar", revision_id=UUID("53128f06-bef6-5967-85eb-852ccfaa7b88")
    )
    old = read_ready(
        service,
        SecurityHistoryReference(ref.security_sid, date.max, ref.knowledge_cutoff_at, (ref,), ()),
    )
    revision = UUID("3e3c5b06-be06-5b11-92d4-4be32cab01ac")
    with e.connect() as c:
        fingerprint = c.scalar(
            text(
                "SELECT revision_fingerprint FROM data.dataset_revision "
                "WHERE dataset_revision_id=:id"
            ),
            dict(id=revision),
        )
    fresh = service.reader.read(
        dataset_revision_id=revision,
        revision_fingerprint=fingerprint,
        data_root=root,
        request=DatasetReadRequest(subject_keys=(str(listing),)),
    ).frame
    for frame in (old, fresh):
        frame["session_date"] = pd.to_datetime(frame.session_date)
    old = old.loc[old.session_date.isin(fresh.session_date)]
    assert len(old) == len(fresh) and len(old) >= 1272
    assert market_coordinates_equal(old, fresh), {
        c: (str(old[c].dtype), str(fresh[c].dtype), str(old[c].iloc[0]), str(fresh[c].iloc[0]))
        for c in set(old) & set(fresh)
        if c != "session_date"
        and not old.set_index("session_date")[c].equals(fresh.set_index("session_date")[c])
    }
    changed = fresh.copy()
    changed.loc[changed.index[-1], "cash_dividend"] += 0.01
    assert not market_coordinates_equal(old, changed)
