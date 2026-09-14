from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy import create_engine, event, select

from style_rotation.catalog.research_contract_types import MarketTimingInputBindingSeed
from style_rotation.catalog.research_methods import load_research_method_registry
from style_rotation.product.timing import (
    TIMING_METADATA,
    ProductParentTarget,
    ProductTimingConfiguration,
    ProductTimingRuntime,
    ProductTimingStore,
    TimingProductError,
)
from style_rotation.product.timing_inputs import (
    configuration_from_candidate,
    product_timing_stream_from_factors,
)
from style_rotation.strategy.market_timing import TimingObservation
from style_rotation.strategy.timing_runtime import evaluate_market_timing_stream


def _fixture(tmp_path, *, schedule="weekly"):
    engine = create_engine(f"sqlite:///{tmp_path / 'isolated-timing.db'}").execution_options(
        schema_translate_map={"product": None}
    )
    TIMING_METADATA.create_all(engine)
    methods = load_research_method_registry(
        Path(__file__).resolve().parents[2] / "v0.25/registries/research_methods.v0.25.0.json"
    )
    method = methods.market_timing_methods[0]
    method = method.model_copy(
        update={
            "rule": method.rule.model_copy(
                update={
                    "minimum_reference_observations": 2,
                    "first_ready_policy": "apply_thresholds",
                }
            )
        }
    )
    config = ProductTimingConfiguration(
        product_version_id=uuid4(),
        contract_release_sha256="a" * 64,
        method=method,
        factor_definition_id="core.normalized_atr.w20",
        anchor_security="cn:xshg:510300",
        anchor_security_sid=uuid4(),
        parent_source="fixed_basket" if schedule is None else "cross_sectional",
        parent_schedule=schedule,
        parent_configuration_fingerprint="b" * 64,
        history_start_session=date(2024, 1, 1),
    )
    store = ProductTimingStore(engine)
    store.register(config)
    calendar = tuple(day.date() for day in pd.bdate_range("2024-01-01", periods=12))
    return engine, store, config, calendar


def _stream(config, calendar, end, *, revision="revision-1", values=None):
    if values is None:
        values = [1, 2, 1, 2, 1, 99, 99, 0, 0, 0, 0, 0]
    return evaluate_market_timing_stream(
        MarketTimingInputBindingSeed(
            scope="MARKET",
            factor_definition_id=config.factor_definition_id,
            anchor_security=config.anchor_security,
            factor_series_revision_id=revision,
        ),
        config.method.rule,
        tuple(
            TimingObservation(
                session_date=day,
                raw_value=values[i],
                known_at=datetime.combine(day, datetime.min.time(), UTC),
                decision_cutoff=datetime.combine(day, datetime.max.time(), UTC),
            )
            for i, day in enumerate(calendar[: end + 1])
        ),
    )


def _parent(day, weights=(("security-a", Decimal(1)),)):
    return ProductParentTarget(
        target_id=f"parent-{day}",
        source_configuration_fingerprint="b" * 64,
        decision_session=day,
        known_at=datetime.combine(day, datetime.min.time(), UTC),
        asset_weights=weights,
    )


def _run(store, config, calendar, index, *, parent=None, revision="revision-1", values=None):
    return ProductTimingRuntime(store).run_day(
        config.product_version_id,
        stream=_stream(config, calendar, index, revision=revision, values=values),
        calendar_revision_id=config.anchor_security_sid,
        calendar=calendar,
        parent=parent,
    )


def test_restart_daily_timing_uses_latest_parent_and_exact_reruns(tmp_path):
    engine, store, config, calendar = _fixture(tmp_path)
    friday, reused = _run(store, config, calendar, 4, parent=_parent(calendar[4]))
    assert not reused and friday.emit_target and friday.risk_scalar == 1
    # Fresh store/runtime: no Python in-memory state is needed after restart.
    monday, _ = _run(ProductTimingStore(engine), config, calendar, 5, revision="revision-2")
    assert monday.parent == friday.parent
    assert monday.emit_target and monday.risk_scalar == 0 and monday.cash_weight == 1
    tuesday, _ = _run(store, config, calendar, 6, revision="revision-3")
    assert not tuesday.emit_target and tuesday.target_identity == monday.target_identity
    wednesday, _ = _run(store, config, calendar, 7, revision="revision-4")
    assert wednesday.emit_target and wednesday.risk_scalar == 1
    assert wednesday.asset_weights == friday.asset_weights
    repeated, reused = _run(store, config, calendar, 5, revision="revision-2")
    assert reused and repeated == monday
    assert store.read(config.product_version_id) == wednesday
    with pytest.raises(TimingProductError, match="conflicting_daily_replay"):
        _run(store, config, calendar, 5, revision="rewritten-revision")
    assert store.read(config.product_version_id) == wednesday


def test_failure_rolls_back_state_and_head_then_retry_succeeds(tmp_path):
    engine, store, config, calendar = _fixture(tmp_path)
    first, _ = _run(store, config, calendar, 4, parent=_parent(calendar[4]))

    def fail_insert(connection, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO main.timing_daily_state"):
            raise RuntimeError("injected write failure")

    event.listen(engine, "before_cursor_execute", fail_insert)
    with pytest.raises(RuntimeError, match="injected write failure"):
        _run(store, config, calendar, 5)
    event.remove(engine, "before_cursor_execute", fail_insert)
    assert store.read(config.product_version_id) == first
    assert store.read(config.product_version_id, calendar[5]) is None
    record, reused = _run(store, config, calendar, 5)
    assert not reused and record.decision_session == calendar[5]


def test_history_revision_and_calendar_gaps_preserve_previous_head(tmp_path):
    _, store, config, calendar = _fixture(tmp_path)
    first, _ = _run(store, config, calendar, 4, parent=_parent(calendar[4]))
    with pytest.raises(TimingProductError, match="catchup_required"):
        _run(store, config, calendar, 6)
    # Same sorted distribution but reordered history must also be detected.
    with pytest.raises(TimingProductError, match="consumed_history_changed"):
        _run(store, config, calendar, 5, values=[2, 1, 1, 2, 1, 99])
    with pytest.raises(TimingProductError, match="parent_update_is_not_due"):
        _run(store, config, calendar, 5, parent=_parent(calendar[5]))
    assert store.read(config.product_version_id) == first


def test_fixed_basket_can_start_midweek_and_versions_are_immutable(tmp_path):
    _, store, config, calendar = _fixture(tmp_path, schedule=None)
    record, _ = _run(store, config, calendar, 2, parent=_parent(calendar[2]))
    assert record.emit_target
    with pytest.raises(TimingProductError, match="immutable"):
        store.register(config.model_copy(update={"anchor_security": "different-security"}))
    assert store.configuration(config.product_version_id) == config


def test_rebalance_and_timing_switch_publish_one_combined_target(tmp_path):
    engine, store, config, calendar = _fixture(tmp_path)
    values = [1] * 9 + [99]
    for i in range(4, 9):
        _run(
            store,
            config,
            calendar,
            i,
            parent=_parent(calendar[i]) if i == 4 else None,
            values=values,
        )
    parent = _parent(calendar[9], (("security-b", Decimal(1)),))
    final, _ = _run(store, config, calendar, 9, parent=parent, values=values)
    assert final.parent == parent and final.emit_target and final.cash_weight == 1
    assert final.asset_weights == (("security-b", Decimal(0)),)
    with engine.connect() as connection:
        rows = connection.execute(
            select(TIMING_METADATA.tables["product.timing_daily_state"])
        ).all()
    assert len(rows) == 6


def test_stale_writer_cannot_advance_head(tmp_path):
    _, store, config, calendar = _fixture(tmp_path)
    first, _ = _run(store, config, calendar, 4, parent=_parent(calendar[4]))
    second, _ = _run(store, config, calendar, 5)
    stale = second.model_copy(
        update={
            "decision_session": date(2024, 1, 9),
            "previous_record_fingerprint": first.fingerprint,
        }
    )
    with pytest.raises(TimingProductError, match="head_changed"):
        store.publish(stale)
    assert store.read(config.product_version_id) == second


def test_daily_catchup_stops_at_missing_parent_and_resumes(tmp_path):
    _, store, config, calendar = _fixture(tmp_path)
    runtime = ProductTimingRuntime(store)
    kwargs = dict(
        stream=_stream(config, calendar, 9),
        calendar_revision_id=config.anchor_security_sid,
        calendar=calendar,
    )
    with pytest.raises(TimingProductError, match="legal_parent_target_is_required"):
        runtime.run_pending(
            config.product_version_id, parents={calendar[4]: _parent(calendar[4])}, **kwargs
        )
    assert store.read(config.product_version_id).decision_session == calendar[8]
    records = runtime.run_pending(
        config.product_version_id, parents={calendar[9]: _parent(calendar[9])}, **kwargs
    )
    assert len(records) == 1 and records[0].decision_session == calendar[9]
    assert runtime.run_pending(config.product_version_id, parents={}, **kwargs) == ()


def test_factor_adapter_uses_ordinary_anchor_rows_and_exact_revision(tmp_path, monkeypatch):
    _, _, config, calendar = _fixture(tmp_path, schedule=None)
    revision = uuid4()
    publication = SimpleNamespace(dataset_revision_id=revision)

    def dataset(key, *, definition_id):
        assert key == "factor_value_daily" and definition_id == config.factor_definition_id
        return publication

    factors = SimpleNamespace(
        context=SimpleNamespace(
            security_asset_states=(
                SimpleNamespace(
                    security_key=config.anchor_security,
                    security_sid=config.anchor_security_sid,
                ),
            )
        ),
        dataset=dataset,
    )
    values = pd.DataFrame(
        [
            dict(
                factor_definition_id=config.factor_definition_id,
                security_sid=str(sid),
                session_date=day,
                value=value,
                known_at=datetime.combine(day, datetime.min.time(), UTC),
            )
            for sid, value in [(config.anchor_security_sid, 1.5), (uuid4(), 999)]
            for day in calendar[:3]
        ]
    )
    monkeypatch.setattr(
        "style_rotation.product.timing_inputs.load_factor_dataset", lambda result, key: values
    )
    cutoffs = {day: datetime.combine(day, datetime.max.time(), UTC) for day in calendar[:3]}
    stream = product_timing_stream_from_factors(config, factors, decision_cutoffs=cutoffs)
    assert stream.binding.factor_series_revision_id == str(revision)
    assert [event.observation.raw_value for event in stream.events] == [1.5] * 3
    values.loc[0, "value"] = float("nan")
    assert (
        product_timing_stream_from_factors(config, factors, decision_cutoffs=cutoffs)
        .events[0]
        .observation.raw_value
        is None
    )
    values.drop(index=0, inplace=True)
    with pytest.raises(TimingProductError, match="daily_row_is_absent"):
        product_timing_stream_from_factors(config, factors, decision_cutoffs=cutoffs)


def test_factor_adapter_rejects_wrong_security_mapping(tmp_path):
    _, _, config, _ = _fixture(tmp_path)
    factors = SimpleNamespace(
        context=SimpleNamespace(
            security_asset_states=(
                SimpleNamespace(
                    security_key=config.anchor_security,
                    security_sid=uuid4(),
                ),
            )
        )
    )
    with pytest.raises(TimingProductError, match="pinned_security_identity"):
        product_timing_stream_from_factors(config, factors, decision_cutoffs={})


def test_candidate_registration_pins_full_parent_semantics(tmp_path):
    _, store, config, _ = _fixture(tmp_path)
    manifest = Path(__file__).resolve().parents[2] / "v0.25/contract_release.v0.25.0.json"
    first = configuration_from_candidate(
        manifest,
        candidate_key="CN_ETF_INDUSTRY_M_EW5_K2_NATR20_F0",
        product_version_id=uuid4(),
        anchor_security_sid=config.anchor_security_sid,
        history_start_session=config.history_start_session,
    )
    second = configuration_from_candidate(
        manifest,
        candidate_key="CN_ETF_INDUSTRY_M_EW5_K3_NATR20_F0",
        product_version_id=first.product_version_id,
        anchor_security_sid=config.anchor_security_sid,
        history_start_session=config.history_start_session,
    )
    assert first.parent_configuration_fingerprint != second.parent_configuration_fingerprint
    assert first.method.rule.minimum_reference_observations == 252
    store.register(first)
    with pytest.raises(TimingProductError, match="immutable"):
        store.register(second)
    with pytest.raises(TimingProductError, match="no_registered_timing_overlay"):
        configuration_from_candidate(
            manifest,
            candidate_key="CN_ETF_INDUSTRY_M_EW3_K1_BASE",
            product_version_id=uuid4(),
            anchor_security_sid=config.anchor_security_sid,
            history_start_session=config.history_start_session,
        )
