from __future__ import annotations

from dataclasses import replace
from threading import Event, RLock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, String, Table, create_engine

from style_rotation.api.app import create_app
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.product import rotation_scheduler
from style_rotation.product.rotation_promotion import (
    _restored_input_channel,
    _validate_input_channel,
)
from style_rotation.product.rotation_scheduler import (
    ProductTimingScheduler,
    RotationParentCoordinator,
)
from style_rotation.product.runtime import ProductRecommendationError, ProductRecommendationService
from style_rotation.product.timing import TimingProductError
from style_rotation.product.timing_service import ProductTimingService
from tests.unit.test_v025_rotation_promotion import _SQLiteUUID
from tests.unit.test_v025_timing_service import _Reader, _service_fixture


def test_industry_product_refreshes_separate_anchor_pool_in_dependency_order(tmp_path):
    _, store, _, _, binding, source, refresh = _service_fixture(tmp_path)
    binding = replace(
        binding,
        activation_channel="production_cn_etf_industry6",
        input_activation_channel="production_cn_etf_style9_plus_star1",
    )
    refresh.result = replace(refresh.result, activation_channel=binding.factor_activation_channel)
    calls = []
    original_refresh = refresh.ensure_current
    original_load = source.load

    def ensure(channel):
        calls.append(("refresh", channel))
        return original_refresh(channel)

    def load(*args):
        calls.append(("factors", binding.factor_activation_channel))
        return original_load(*args)

    refresh.ensure_current = ensure
    source.load = load
    service = ProductTimingService(
        store=store,
        refresh=refresh,
        source=source,
        bindings={binding.product_key: binding},
        before_run=lambda actual: calls.append(("parent", actual.activation_channel)),
    )
    service.run_due(binding.product_key)
    assert calls == [
        ("parent", binding.activation_channel),
        ("refresh", binding.factor_activation_channel),
        ("factors", binding.factor_activation_channel),
    ]
    assert store.read(binding.product_version_id) is not None


def test_parent_failure_prevents_anchor_refresh_and_keeps_old_head(tmp_path):
    service, store, config, _, binding, source, refresh = _service_fixture(tmp_path)
    first = service.run_due(binding.product_key)
    count = refresh.calls

    def fail(_):
        raise TimingProductError("parent_not_ready")

    guarded = ProductTimingService(
        store=store,
        refresh=refresh,
        source=source,
        bindings={binding.product_key: binding},
        before_run=fail,
    )
    with pytest.raises(TimingProductError, match="parent_not_ready"):
        guarded.run_due(binding.product_key)
    assert refresh.calls == count
    assert store.read(config.product_version_id) == first.current


@pytest.mark.parametrize("profile", ["research_backtest", "production_current"])
def test_anchor_channel_must_match_factor_evidence(profile):
    lane = PRODUCTION_LANES["cn_etf_style9_plus_star1"]
    context = SimpleNamespace(
        profile=profile,
        activation_channel=(
            lane.research_source_channel
            if profile == "research_backtest"
            else lane.activation_channel
        ),
    )
    factors = SimpleNamespace(context=context)
    _validate_input_channel(lane.activation_channel, factors)
    with pytest.raises(ValueError, match="differs_from_anchor_evidence"):
        _validate_input_channel(PRODUCTION_LANES["cn_etf_industry6"].activation_channel, factors)
    with pytest.raises(ValueError, match="not_registered"):
        _restored_input_channel({})


def test_parent_runtime_version_guard_runs_before_configuration_or_refresh():
    runtime = object.__new__(ProductRecommendationService)
    runtime._lock = RLock()
    runtime._binding = lambda key: SimpleNamespace(product_version_id=uuid4())
    with pytest.raises(ProductRecommendationError, match="active_version_differs"):
        runtime.run_due("parent", expected_product_version_id=uuid4())


def test_coordinator_checks_deployments_and_parent_result(tmp_path, monkeypatch):
    _, _, _, _, binding, _, _ = _service_fixture(tmp_path)
    metadata = MetaData()
    definition = Table(
        "definitions",
        metadata,
        Column("product_definition_id", _SQLiteUUID(), primary_key=True),
        Column("product_key", String),
    )
    deployment = Table(
        "deployments",
        metadata,
        Column("product_definition_id", _SQLiteUUID(), primary_key=True),
        Column("deployed_product_version_id", _SQLiteUUID()),
        Column("lifecycle_state", String),
    )
    monkeypatch.setattr(rotation_scheduler, "_DEFINITION", definition)
    monkeypatch.setattr(rotation_scheduler, "_DEPLOYMENT", deployment)
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    with engine.begin() as connection:
        for key, version in (
            (binding.product_key, binding.product_version_id),
            ("parent", binding.parent_product_version_id),
        ):
            identifier = uuid4()
            connection.execute(
                definition.insert().values(product_definition_id=identifier, product_key=key)
            )
            connection.execute(
                deployment.insert().values(
                    product_definition_id=identifier,
                    deployed_product_version_id=version,
                    lifecycle_state="active",
                )
            )
    calls = []
    result = SimpleNamespace(
        product_key="parent",
        product_version_id=binding.parent_product_version_id,
        status="completed",
        product_recommendation_id=uuid4(),
    )

    def run(key, *, expected_product_version_id):
        calls.append((key, expected_product_version_id))
        return result

    coordinator = RotationParentCoordinator(engine, SimpleNamespace(run_due=run))
    coordinator(binding)
    assert calls == [("parent", binding.parent_product_version_id)]
    result.status = "failed"
    with pytest.raises(TimingProductError, match="not_ready"):
        coordinator(binding)
    with engine.begin() as connection:
        connection.execute(deployment.update().values(lifecycle_state="paused"))
    count = len(calls)
    with pytest.raises(TimingProductError, match="deployment_changed"):
        coordinator(binding)
    assert len(calls) == count
    engine.dispose()


def test_scheduler_is_explicit_isolates_failures_and_closes():
    finished = Event()
    calls = []

    def run(key):
        calls.append(key)
        if key == "bad":
            raise ValueError("failed product")
        finished.set()

    scheduler = ProductTimingScheduler(
        SimpleNamespace(product_keys=lambda: ("bad", "good"), run_due=run)
    )
    assert calls == []
    scheduler.start()
    scheduler.start()
    assert finished.wait(3)
    scheduler.close()
    assert calls == ["bad", "good"]
    assert not scheduler._thread.is_alive()


def test_scheduler_respects_write_guard():
    blocked = Event()
    calls = []

    def require_write():
        blocked.set()
        raise ValueError("maintenance_read_only")

    scheduler = ProductTimingScheduler(
        SimpleNamespace(product_keys=lambda: ("product",), run_due=calls.append),
        require_write=require_write,
    )
    scheduler.start()
    assert blocked.wait(3)
    scheduler.close()
    assert calls == []


def test_app_cannot_enable_scheduler_without_explicit_timing_service():
    with pytest.raises(ValueError, match="explicit_service"):
        create_app(enable_product_timing_scheduler=True)


@pytest.mark.parametrize("enabled", [False, True])
def test_app_manages_only_explicit_scheduler_lifecycle(tmp_path, monkeypatch, enabled):
    calls = []
    service, _, _, _, _, _, refresh = _service_fixture(tmp_path)

    class Scheduler:
        def __init__(self, actual, *, require_write):
            assert actual is service and callable(require_write)
            calls.append("constructed")

        def start(self):
            calls.append("started")

        def close(self):
            calls.append("closed")

    monkeypatch.setattr("style_rotation.api.app.ProductTimingScheduler", Scheduler)
    app = create_app(_Reader(), product_timing=service, enable_product_timing_scheduler=enabled)
    with TestClient(app):
        assert calls == (["constructed", "started"] if enabled else [])
    assert calls == (["constructed", "started", "closed"] if enabled else [])
    assert refresh.calls == 0
