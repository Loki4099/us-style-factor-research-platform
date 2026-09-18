from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from style_rotation.api.actor_context import TrustedLocalActorContext
from style_rotation.api.app import create_app
from style_rotation.data.refresh.production_current import ProductionCurrentRefreshResult
from style_rotation.product.persistence import (
    ProductRecommendationMember,
    ProductRecommendationRecord,
)
from style_rotation.product.timing import ProductTimingRuntime, TimingProductError
from style_rotation.product.timing_service import (
    CanonicalProductionTimingSource,
    ProductionTimingBatch,
    ProductTimingService,
    TimingParentRecommendation,
    TimingProductBinding,
)
from style_rotation.runtime.current_state import ConfiguredCurrentRuntimeState
from style_rotation.strategy.timing_runtime import MarketTimingStream
from tests.unit.test_v025_product_timing import _fixture, _stream


def _recommendation(config, binding, calendar, index):
    day = calendar[index]
    return TimingParentRecommendation(
        config.parent_configuration_fingerprint,
        ProductRecommendationRecord(
            product_version_id=binding.parent_product_version_id,
            decision_session=day,
            decision_cutoff_at=datetime.combine(day, datetime.max.time(), UTC),
            data_known_at=datetime.combine(day, datetime.min.time(), UTC),
            published_at=datetime.combine(day, datetime.max.time(), UTC),
            effective_session=calendar[index + 1],
            asset_pool_revision_id=uuid4(),
            quality_gate_id=uuid4(),
            schedule_id=uuid4(),
            signal_transformation_fingerprint="c" * 64,
            strategy_identity="d" * 64,
            members=(
                ProductRecommendationMember(
                    member_role="risk",
                    member_key="risk:asset",
                    security_sid=uuid4(),
                    selected=True,
                    retained_by_buffer=False,
                    target_weight=1,
                ),
            ),
        ),
    )


class _Refresh:
    def __init__(self, binding, calendar):
        self.calls = 0
        self.result = ProductionCurrentRefreshResult(
            lane="cn_etf",
            activation_channel=binding.activation_channel,
            target_session=calendar[5].isoformat(),
            status="already_current",
            head_generation=7,
            network_request_count=0,
        )

    def ensure_current(self, activation_channel):
        self.calls += 1
        assert activation_channel == self.result.activation_channel
        return self.result


class _Source:
    def __init__(self, batch):
        self.batch = batch
        self.calls = 0
        self.error = None

    def load(self, binding, configuration, refresh):
        self.calls += 1
        if self.error:
            raise self.error
        return self.batch


def _service_fixture(tmp_path):
    _, store, config, calendar = _fixture(tmp_path)
    binding = TimingProductBinding(
        "rotation", config.product_version_id, "production_cn_etf", uuid4()
    )
    stream = _stream(config, calendar, 5, revision=str(uuid4()))
    parent = _recommendation(config, binding, calendar, 4)
    source = _Source(ProductionTimingBatch(stream, calendar, uuid4(), uuid4(), uuid4(), (parent,)))
    refresh = _Refresh(binding, calendar)
    service = ProductTimingService(
        store=store, refresh=refresh, source=source, bindings={binding.product_key: binding}
    )
    return service, store, config, calendar, binding, source, refresh


def test_refresh_factor_parent_and_daily_state_pipeline_is_idempotent(tmp_path):
    service, store, config, calendar, binding, source, refresh = _service_fixture(tmp_path)
    result = service.run_due(binding.product_key)
    assert result.published_sessions == calendar[4:6]
    assert result.current.risk_scalar == 0
    assert result.current.parent.decision_session == calendar[4]
    lineage = result.current.production_input_lineage
    assert lineage.quality_gate_id == source.batch.quality_gate_id
    assert lineage.asset_pool_revision_id == source.batch.asset_pool_revision_id
    assert lineage.production_head_generation == 7
    assert store.read(config.product_version_id) == result.current
    repeated = service.run_due(binding.product_key)
    assert repeated.reused and repeated.published_sessions == ()
    assert refresh.calls == 2 and source.calls == 1
    refresh.result = replace(refresh.result, head_generation=8)
    with pytest.raises(TimingProductError, match="source_changed_requires_rebuild"):
        service.run_due(binding.product_key)
    assert service.current(binding.product_key) == result.current
    with pytest.raises(TimingProductError, match="own_recommendations"):
        ProductTimingService(
            store=store,
            source=source,
            refresh=refresh,
            bindings={
                binding.product_key: replace(
                    binding, parent_product_version_id=binding.product_version_id
                )
            },
        )


def test_failed_refresh_or_stale_input_preserves_last_recommendation(tmp_path):
    service, _, _, calendar, binding, source, refresh = _service_fixture(tmp_path)
    previous = service.run_due(binding.product_key).current
    refresh.result = replace(refresh.result, target_session=calendar[6].isoformat())
    with pytest.raises(TimingProductError, match="inputs_do_not_reach"):
        service.run_due(binding.product_key)
    assert service.current(binding.product_key) == previous
    refresh.result = replace(refresh.result, status="failed")
    with pytest.raises(TimingProductError, match="refresh_result_is_not_usable"):
        service.run_due(binding.product_key)
    assert service.current(binding.product_key) == previous


@pytest.mark.parametrize("fault", ["version", "configuration", "execution", "duplicate"])
def test_wrong_parent_evidence_is_rejected_before_publication(tmp_path, fault):
    service, store, config, _, binding, source, _ = _service_fixture(tmp_path)
    parent = source.batch.parents[0]
    if fault == "version":
        parent = replace(
            parent,
            recommendation=parent.recommendation.model_copy(update={"product_version_id": uuid4()}),
        )
    elif fault == "configuration":
        parent = replace(parent, configuration_fingerprint="f" * 64)
    elif fault == "execution":
        parent = replace(
            parent,
            recommendation=parent.recommendation.model_copy(
                update={"effective_session": parent.recommendation.decision_session}
            ),
        )
    source.batch = replace(
        source.batch, parents=(parent, parent) if fault == "duplicate" else (parent,)
    )
    with pytest.raises(TimingProductError):
        service.run_due(binding.product_key)
    assert store.read(config.product_version_id) is None


def test_shortened_history_cannot_reset_the_timing_reference_population(tmp_path):
    _, store, config, calendar, _, source, _ = _service_fixture(tmp_path)
    stream = source.batch.stream
    shortened = MarketTimingStream(stream.binding, stream.rule, stream.events[:1])
    # The first date is also checked against the persisted history origin, not just row continuity.
    wrong_config = config.model_copy(
        update={"product_version_id": uuid4(), "history_start_session": calendar[1]}
    )
    store.register(wrong_config)
    with pytest.raises(TimingProductError, match="history_start"):
        ProductTimingRuntime(store).run_day(
            wrong_config.product_version_id,
            stream=shortened,
            calendar_revision_id=uuid4(),
            calendar=calendar,
        )


class _Reader:
    def database_revision(self):
        return "v025-isolated-test"


def _client(service=None, *, mode="active", operator=True):
    return TestClient(
        create_app(
            _Reader(),
            product_timing=service,
            current_runtime_state=ConfiguredCurrentRuntimeState(mode=mode),
            actor_context=TrustedLocalActorContext(
                actor_key="local-test", operator_enabled=operator
            ),
        )
    )


def test_timing_api_run_and_compact_read_do_not_expose_checkpoint_history(
    tmp_path, frozen_v024_runtime
):
    service, _, _, _, _, source, _ = _service_fixture(tmp_path)
    with _client(service) as client:
        capability = client.get("/api/v2/current/product-timing")
        assert capability.status_code == 200 and capability.json()[0]["can_run"]
        wrong_version = client.post(
            f"/api/v2/current/products/rotation/timing/run?expected_product_version_id={uuid4()}"
        )
        assert wrong_version.status_code == 409 and source.calls == 0
        empty = client.get("/api/v2/current/products/rotation/timing")
        assert empty.status_code == 200 and empty.json()["state"] is None
        response = client.post("/api/v2/current/products/rotation/timing/run")
        assert response.status_code == 200
        payload = response.json()
        assert payload["state"] == "defensive" and Decimal(payload["cash_weight"]) == 1
        assert "checkpoint" not in payload and "sorted_history" not in response.text
        current = client.get("/api/v2/current/products/rotation/timing")
        assert current.json()["target_identity"] == payload["target_identity"]
        assert source.calls == 1
        unknown = client.post("/api/v2/current/products/missing/timing/run")
        assert unknown.status_code == 409


@pytest.mark.parametrize(
    "mode,operator,status", [("maintenance_read_only", True, 423), ("active", False, 403)]
)
def test_timing_api_respects_existing_mutation_controls(
    tmp_path, mode, operator, status, frozen_v024_runtime
):
    service, store, config, _, _, _, refresh = _service_fixture(tmp_path)
    with _client(service, mode=mode, operator=operator) as client:
        assert not client.get("/api/v2/current/product-timing").json()[0]["can_run"]
        response = client.post("/api/v2/current/products/rotation/timing/run")
        assert response.status_code == status
    assert refresh.calls == 0 and store.read(config.product_version_id) is None


def test_unconfigured_timing_runtime_has_stable_routes_and_explicit_unavailability():
    with _client() as client:
        assert client.get("/api/v2/current/products/rotation/timing").status_code == 503
        assert client.get("/api/v2/current/product-timing").status_code == 503


def test_canonical_source_uses_separate_anchor_plan_and_passed_head(tmp_path, monkeypatch):
    import pandas as pd

    _, _, config, calendar, binding, source, refresh = _service_fixture(tmp_path)
    binding = replace(
        binding,
        activation_channel="production_cn_etf_industry6",
        input_activation_channel="production_cn_etf_style9_plus_star1",
    )
    refresh.result = replace(refresh.result, activation_channel=binding.factor_activation_channel)
    calls = []
    request = SimpleNamespace(
        profile="production_current",
        activation_channel=binding.factor_activation_channel,
        window=SimpleNamespace(
            result_end_session=calendar[5], input_history_start=config.history_start_session
        ),
        asset_selection_mode="subset",
        selected_security_sids=(config.anchor_security_sid,),
    )
    context = SimpleNamespace(
        contract_release_sha256=config.contract_release_sha256,
        head_generation_at_resolution=7,
        calendar_keys=("XSHG",),
        market_keys=("CN",),
        calendar_revision_id=uuid4(),
        asset_pool_revision_id=uuid4(),
        quality_gate_id=uuid4(),
    )
    frame = pd.DataFrame(
        {
            "calendar_key": ["XSHG"] * 6,
            "session_date": calendar[:6],
            "close_at_utc": [
                datetime.combine(day, datetime.max.time(), UTC) for day in calendar[:6]
            ],
        }
    )
    inputs = SimpleNamespace(_frame_view=lambda key: frame)

    def resolve(actual):
        assert actual is request
        calls.append("resolve_passed_pool")
        return context

    def load_inputs(actual):
        assert actual is context
        calls.append("load_pinned_inputs")
        return inputs

    factors = object()

    def materialize(actual, factor_request):
        assert actual is inputs
        assert factor_request.definition_ids == (config.factor_definition_id,)
        assert factor_request.materialization_start == config.history_start_session
        assert factor_request.materialization_end == calendar[5]
        calls.append("ordinary_factor_materialization")
        return factors

    def build_stream(actual, result, *, decision_cutoffs):
        assert actual is config and result is factors
        assert tuple(decision_cutoffs) == calendar[:6]
        calls.append("verified_factor_adapter")
        return source.batch.stream

    monkeypatch.setattr(
        "style_rotation.product.timing_service.product_timing_stream_from_factors", build_stream
    )
    monkeypatch.setattr(
        "style_rotation.product.timing_service.next_market_session", lambda **kwargs: calendar[6]
    )
    loader = CanonicalProductionTimingSource(
        run_contexts=SimpleNamespace(resolve=resolve, load_required_inputs=load_inputs),
        factors=SimpleNamespace(materialize=materialize),
        plan_factory=lambda *args: request,
        parents=SimpleNamespace(recommendations=lambda *args, **kwargs: source.batch.parents),
    )
    batch = loader.load(binding, config, refresh.result)
    assert batch.calendar == calendar[:7] and batch.quality_gate_id == context.quality_gate_id
    assert calls == [
        "resolve_passed_pool",
        "load_pinned_inputs",
        "ordinary_factor_materialization",
        "verified_factor_adapter",
    ]
    context.head_generation_at_resolution = 8
    with pytest.raises(TimingProductError, match="head_or_release_changed"):
        loader.load(binding, config, refresh.result)
    request.selected_security_sids = (uuid4(), config.anchor_security_sid)
    with pytest.raises(TimingProductError, match="exact_anchor_history"):
        loader.load(binding, config, refresh.result)


def test_scheduled_scan_keeps_independent_products_running(tmp_path):
    _, store, config, _, binding, source, refresh = _service_fixture(tmp_path)
    other = config.model_copy(update={"product_version_id": uuid4()})
    store.register(other)

    def load(actual_binding, configuration, refreshed):
        if actual_binding.product_key == "a_failed":
            raise TimingProductError("upstream_parent_not_ready")
        return source.batch

    service = ProductTimingService(
        store=store,
        refresh=refresh,
        source=SimpleNamespace(load=load),
        bindings={
            "a_failed": replace(binding, product_key="a_failed"),
            "b_ok": replace(
                binding, product_key="b_ok", product_version_id=other.product_version_id
            ),
        },
    )
    outcomes = service.run_pending_products()
    assert isinstance(outcomes["a_failed"], TimingProductError)
    assert outcomes["b_ok"].current.product_version_id == other.product_version_id
    assert store.read(config.product_version_id) is None
    assert store.read(other.product_version_id) is not None
