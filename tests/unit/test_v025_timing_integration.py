from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.products import ProductRegistry
from style_rotation.catalog.research_contract_types import MarketTimingInputBindingSeed
from style_rotation.catalog.research_methods import load_research_method_registry
from style_rotation.config.contract_release import load_contract_release
from style_rotation.config.current_release import current_release_manifest
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    BacktestRuntime,
    BacktestRuntimeError,
    _index_context,
    _market_panel,
    _timing_execution_target,
)
from style_rotation.experiment.runtime import ExperimentRuntimeError, ExperimentTimingBinding
from style_rotation.experiment.schedule import DecisionScheduleService
from style_rotation.product.promotion import ProductPromotionError, ProductPromotionService
from style_rotation.strategy.market_timing import (
    OverlayTarget,
    TimingObservation,
    TimingTargetDecision,
)
from style_rotation.strategy.runtime import StrategyRuntime
from style_rotation.strategy.timing_runtime import (
    MarketTimingStream,
    build_market_timing_overlay,
    evaluate_market_timing_stream,
)
from tests.unit.test_v024_strategy_experiment_runtime import (
    _fixture,
    _pipeline_fixture,
    _strategy_request,
)

ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "v0.25"


def _method(floor: str = "f0"):
    methods = load_research_method_registry(CANDIDATE / "registries/research_methods.v0.25.0.json")
    method = next(m for m in methods.market_timing_methods if m.method_key.endswith("_" + floor))
    # Small synthetic fixture has only 70 sessions; the released preset remains min252.
    return method.model_copy(
        update={"rule": method.rule.model_copy(update={"minimum_reference_observations": 5})}
    )


def _stream(inputs, method):
    calendar = inputs._frame_view("calendar").sort_values("session_date")
    observations = []
    for i, row in enumerate(calendar.itertuples(index=False)):
        value = 100.0 + i if i % 12 in (6, 7, 8) else float(i % 5)
        observations.append(
            TimingObservation(
                session_date=pd.Timestamp(row.session_date).date(),
                known_at=pd.Timestamp(row.close_at_utc).to_pydatetime(),
                decision_cutoff=pd.Timestamp(row.close_at_utc).to_pydatetime(),
                raw_value=value,
            )
        )
    binding = MarketTimingInputBindingSeed(
        scope="MARKET",
        factor_definition_id="core.normalized_atr.w20",
        anchor_security="synthetic:anchor",
        factor_series_revision_id="synthetic:factor-revision",
    )
    return evaluate_market_timing_stream(binding, method.rule, observations)


def test_five_component_build_identity_is_preserved_after_formal_activation() -> None:
    release = load_contract_release(CANDIDATE / "contract_release.v0.25.0.json")
    assert release.governance.freeze_status == "candidate_not_active"
    assert release.contract_version == "0.25.0" and len(release.components) == 5
    assert current_release_manifest().system_version == "0.26.0"
    products = ProductRegistry.model_validate_json(
        (CANDIDATE / "registries/products.v0.25.0.json").read_text("utf-8")
    )
    assert len(products.deployment_candidates) == 8
    assert sum(c.timing is None for c in products.deployment_candidates) == 1
    assert (
        sum(c.deployment_grade == "P1_ACCEPTANCE_CANDIDATE" for c in products.deployment_candidates)
        == 1
    )
    for candidate in products.deployment_candidates:
        assert candidate.cost_bps_per_side == (10, 20)
        if candidate.timing:
            assert candidate.timing.anchor_security == "cn:xshg:510300"
        else:
            assert candidate.product_key == "CN_ETF_INDUSTRY_M_EW3_K1_BASE"


def test_candidate_rejects_broken_product_factor_reference_even_with_fresh_hash(tmp_path) -> None:
    root = tmp_path / "candidate"
    shutil.copytree(CANDIDATE, root)
    path = root / "registries/products.v0.25.0.json"
    products = json.loads(path.read_text("utf-8"))
    products["deployment_candidates"][0]["timing"]["factor_definition_id"] = "unknown"
    path.write_text(json.dumps(products), encoding="utf-8")
    manifest_path = root / "contract_release.v0.25.0.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    next(c for c in manifest["components"] if c["kind"] == "products")["sha256"] = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="asset-neutral"):
        load_contract_release(manifest_path)


def test_native_backtest_uses_daily_targets_and_cost_neutral_cache() -> None:
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    parent = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    method = _method()
    stream = _stream(inputs, method)
    overlay = build_market_timing_overlay(inputs, parent, stream, method)
    assert len(overlay.decisions) > len(parent.decisions)
    engine = BacktestRuntime()
    request = BacktestRunRequest(uuid.uuid4(), "standard_10bps_per_side")
    result = engine.run(inputs, parent, request, timing=overlay)
    stress = engine.run(
        inputs, parent, replace(request, cost_profile_key="stress_20bps_per_side"), timing=overlay
    )
    assert stress.stats.gross_path_reused
    np.testing.assert_allclose(result.daily_path.gross_nav, stress.daily_path.gross_nav)
    assert stress.daily_path.net_nav.iloc[-1] < result.daily_path.net_nav.iloc[-1]
    assert (result.trades.execution_session > result.trades.decision_session).all()
    assert not result.trades.duplicated(["execution_session", "security_sid"]).any()
    actual = result.trades.groupby("execution_session").signed_weight_change.apply(
        lambda values: values.abs().sum()
    )
    path = result.daily_path.set_index("session_date")
    np.testing.assert_allclose(path.loc[actual.index, "transaction_cost_fraction"], actual * 0.001)
    assert result.daily_path.applied_risk_scalar.min() == 0
    assert result.daily_path.achieved_risk_weight.min() == 0
    half = build_market_timing_overlay(inputs, parent, stream, _method("f50"))
    assert overlay.fingerprint != half.fingerprint
    half_result = engine.run(inputs, parent, request, timing=half)
    assert not half_result.stats.gross_path_reused
    assert half_result.result_fingerprint != result.result_fingerprint
    with pytest.raises(BacktestRuntimeError, match="binding_differs"):
        engine.run(inputs, parent, request, timing=replace(overlay, parent_target_id=uuid.uuid4()))


def test_exact_target_frozen_sale_reserves_capital_and_retries_without_substitution() -> None:
    inputs, _ = _fixture()
    context = inputs.context
    market = _market_panel(inputs._execution_market_view())
    sid_a, sid_b = map(str, context.available_security_sids[:2])
    session = date(2024, 2, 2)
    # One suspended holding; the new parent's B target must not borrow against it.
    states = tuple(
        replace(state, is_tradable=False, reason_codes=("suspended",))
        if str(state.security_sid) == sid_a
        else state
        for state in context.security_asset_states
    )
    identity = context.identity_document()
    identity["security_asset_states"] = tuple(state.identity_document() for state in states)
    from style_rotation.experiment.run_context import sha256_hexdigest

    blocked_context = replace(
        context, security_asset_states=states, run_context_id=sha256_hexdigest(identity)
    )
    decision = TimingTargetDecision(
        date(2024, 2, 1),
        session,
        date(2024, 2, 1),
        True,
        False,
        OverlayTarget(((sid_b, Decimal(1)),), Decimal(0), Decimal(1)),
    )
    target, _, reasons = _timing_execution_target(
        context=blocked_context,
        market=market,
        session=session,
        decision=decision,
        pretrade_weights={sid_a: 0.8},
        context_index=_index_context(blocked_context),
    )
    assert target[sid_a] == 0.8
    assert target[sid_b] == pytest.approx(0.2)
    assert sum(target.values()) == pytest.approx(1)
    assert "pending_sell_order" in reasons
    assert "pending_buy_insufficient_cash_after_frozen_exit" in reasons
    restored, _, reasons = _timing_execution_target(
        context=context,
        market=market,
        session=session,
        decision=decision,
        pretrade_weights=target,
        context_index=_index_context(context),
    )
    assert restored == {sid_b: 1.0} and not reasons


def test_experiment_pipeline_carries_timing_identity_and_requires_paired_costs(tmp_path) -> None:
    runtime, plan, _, _, models = _pipeline_fixture(tmp_path)
    inputs, _ = _fixture()
    method = _method()
    stream = _stream(inputs, method)
    bindings = tuple(
        ExperimentTimingBinding(b.cell_request_id, method, stream) for b in plan.branches
    )
    timed = replace(plan, timing_bindings=bindings)
    assert timed.fingerprint != plan.fingerprint
    with pytest.raises(ExperimentRuntimeError, match="cost_sensitivity"):
        replace(plan, timing_bindings=bindings[:1])
    result = runtime.run(timed)
    assert not result.branch_failures and len(result.cells) == 4
    assert all(cell.timing is not None for cell in result.cells)
    assert models.call_count == 1
    from style_rotation.api.experiment_evidence import _json_bytes

    timing = result.cells[0].timing
    payload = json.loads(
        _json_bytes(
            {
                "events": [item.model_dump(mode="json") for item in timing.stream.events],
                "decisions": [asdict(item) for item in timing.decisions],
            }
        )
    )
    assert len(payload["events"]) == len(timing.stream.events)
    assert all(
        item["execution_session"] > item["decision_session"] for item in payload["decisions"]
    )
    assert len({cell.experiment_run_id for cell in result.cells}) == 4
    assert all("timing_target_fingerprint" in cell.backtest.daily_path for cell in result.cells)
    # Fail before any database or evidence write: the active release cannot persist timing yet.
    service = ProductPromotionService(object(), product_root=tmp_path / "products")
    snapshot = SimpleNamespace(status="completed", result=result, promotion_allowed=True)
    request = SimpleNamespace(
        user_confirmation=True, source_experiment_run_id=result.cells[0].experiment_run_id
    )
    with pytest.raises(ProductPromotionError, match="timing_product_persistence"):
        service.promote(snapshot, request)
    assert not (tmp_path / "products").exists()


def test_forged_state_events_are_rejected() -> None:
    inputs, _ = _fixture()
    stream = _stream(inputs, _method())
    first = stream.events[0].model_copy(update={"state_after": "defensive"})
    with pytest.raises(ValueError, match="causal state rule"):
        MarketTimingStream(stream.binding, stream.rule, (first, *stream.events[1:]))
