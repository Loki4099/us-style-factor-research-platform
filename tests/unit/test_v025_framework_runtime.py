from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pandas as pd
import pytest

from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    run_investment_target_plan,
)
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.strategy.framework_runtime import (
    build_framework_targets,
    daily_decision_calendar,
)
from tests.unit.test_v024_factor_materialization import _inputs
from tests.unit.test_v025_framework_inputs import draft


def fixture():
    bundle = _inputs()
    frames = {role: bundle.frame(role) for role in bundle.roles}
    frames["valuation_market"]["open_adj"] = frames["valuation_market"].close_adj
    frames["benchmark_market"]["open_adj"] = frames["benchmark_market"].close_adj
    bundle = ResolvedRunInputs(context=bundle.context, frames=frames)
    doc = draft()
    doc["branches"][0]["rule"]["minimum_reference_observations"] = 3
    doc["branches"][0]["rule"]["first_ready_policy"] = "apply_thresholds"
    chain = deepcopy(doc["branches"][0]["signals"])
    chain["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    doc["branches"].append(
        {
            "framework": "cross_sectional",
            "signals": chain,
            "top_k": 1,
            "allocation": "equal_weight_selected",
            "frequencies": ["daily", "weekly", "monthly"],
        }
    )
    calendar = daily_decision_calendar(bundle)
    timing = pd.DataFrame(
        [
            {"decision_id": day, "known_at": cutoff, "security_sid": "portfolio", "score": float(i)}
            for i, (day, cutoff) in enumerate(calendar.itertuples(index=False, name=None))
        ]
    )
    cross = pd.DataFrame(
        [
            {"decision_id": day, "known_at": cutoff, "security_sid": str(sid), "score": float(i)}
            for day, cutoff in calendar.itertuples(index=False, name=None)
            for i, sid in enumerate(bundle.context.available_security_sids)
        ]
    )
    return doc, bundle, {"timing": timing, "cross_sectional": cross}


def test_nine_frequency_pairs_execute_in_shared_engine_with_two_costs():
    doc, bundle, scores = fixture()
    plans = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores, input_fingerprint="a" * 64
    )
    assert len(plans) == 9 and len({p.plan.fingerprint for p in plans}) == 9
    for result in plans:
        for cost in ("standard_10bps_per_side", "stress_20bps_per_side"):
            backtest = run_investment_target_plan(
                bundle, result.plan, BacktestRunRequest(uuid4(), cost)
            )
            assert (backtest.daily_path.net_nav > 0).all()
            assert (backtest.daily_path.reserve_weight >= -1e-12).all()
            assert len({d.execution_session for d in result.plan.decisions}) == len(
                result.plan.decisions
            )


def test_independent_timing_uses_equal_weight_investments_and_manual_exposure():
    doc, bundle, scores = fixture()
    doc["branches"] = doc["branches"][:1]
    doc["branches"][0]["frequencies"] = ["daily"]
    result = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc),
        bundle,
        {"timing": scores["timing"]},
        input_fingerprint="a" * 64,
    )[0]
    assert result.plan.decisions
    for decision in result.plan.decisions:
        assert len(decision.target.asset_weights) == 2
        assert all(
            abs(w - Decimal(".15")) < Decimal("1e-15") for _, w in decision.target.asset_weights
        )
        assert abs(decision.target.cash_weight - Decimal(".7")) < Decimal("1e-15")
        assert decision.execution_session > decision.decision_session


def test_weekly_timing_accumulates_daily_references_without_daily_state_updates():
    doc, bundle, scores = fixture()
    doc["branches"] = doc["branches"][:1]
    doc["branches"][0]["frequencies"] = ["weekly"]
    result = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc),
        bundle,
        {"timing": scores["timing"]},
        input_fingerprint="a" * 64,
    )[0]
    trace = result.trace
    assert trace.reference_count.tolist() == list(range(len(trace)))
    previous = "neutral"
    for row in trace.itertuples():
        if not row.timing_due:
            assert row.state == previous
        previous = row.state


def test_duplicate_target_and_future_score_fail_closed():
    doc, bundle, scores = fixture()
    selection = FrameworkExperimentSelection.model_validate(doc)
    plans = build_framework_targets(selection, bundle, scores, input_fingerprint="a" * 64)
    plan = plans[0].plan
    with pytest.raises(ValueError, match="unique_sorted"):
        run_investment_target_plan(
            bundle,
            replace(plan, decisions=(plan.decisions[0], plan.decisions[0])),
            BacktestRunRequest(uuid4(), "standard_10bps_per_side"),
        )
    scores["timing"]["known_at"] = pd.to_datetime(scores["timing"].known_at) + pd.Timedelta(hours=1)
    with pytest.raises(ValueError, match="not_known"):
        build_framework_targets(selection, bundle, scores, input_fingerprint="a" * 64)


def test_selection_order_does_not_change_target_identity():
    doc, bundle, scores = fixture()
    first = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores, input_fingerprint="a" * 64
    )
    doc["branches"].reverse()
    for branch in doc["branches"]:
        branch["frequencies"].reverse()
    second = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores, input_fingerprint="a" * 64
    )
    assert [p.plan.fingerprint for p in first] == [p.plan.fingerprint for p in second]


def test_short_window_does_not_invent_month_end_and_top_k_caps_at_eligible_count():
    doc, bundle, scores = fixture()
    doc["branches"] = doc["branches"][1:]
    doc["branches"][0]["top_k"] = 100
    plans = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc),
        bundle,
        {"cross_sectional": scores["cross_sectional"]},
        input_fingerprint="a" * 64,
    )
    monthly = next(p for p in plans if p.cross_sectional_frequency == "monthly")
    assert not monthly.plan.decisions
    daily = next(p for p in plans if p.cross_sectional_frequency == "daily")
    assert all(len(d.target.asset_weights) == 2 for d in daily.plan.decisions)


def test_missing_cross_score_is_not_silently_dropped():
    doc, bundle, scores = fixture()
    scores["cross_sectional"].loc[:, "score"] = float("nan")
    with pytest.raises(ValueError, match="coverage_incomplete"):
        build_framework_targets(
            FrameworkExperimentSelection.model_validate(doc),
            bundle,
            scores,
            input_fingerprint="a" * 64,
        )


def test_latest_base_target_is_scaled_and_same_day_updates_are_netted_once():
    doc, bundle, scores = fixture()
    doc["branches"][0]["frequencies"] = ["daily"]
    doc["branches"][1]["frequencies"] = ["weekly"]
    # Alternate the daily scalar after warmup so there are midweek exposure changes.
    scores["timing"]["score"] = [
        float(i) if i % 2 else -float(i) for i in range(len(scores["timing"]))
    ]
    result = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores, input_fingerprint="a" * 64
    )[0]
    prior = None
    for decision in result.plan.decisions:
        if decision.parent_changed:
            prior = decision.parent_decision_session
        else:
            assert decision.parent_decision_session == prior
        assert len(decision.target.asset_weights) == 1
    assert any(not d.parent_changed and d.timing_changed for d in result.plan.decisions)
    assert len({d.execution_session for d in result.plan.decisions}) == len(result.plan.decisions)
    result_run = run_investment_target_plan(
        bundle, result.plan, BacktestRunRequest(uuid4(), "standard_10bps_per_side")
    )
    assert (result_run.daily_path.reserve_weight >= -1e-12).all()


def test_aligned_supervised_features_use_investment_labels_and_existing_folds(tmp_path):
    import numpy as np

    from style_rotation.model.runtime import (
        ModelRunRequest,
        ModelRuntime,
        run_aligned_supervised_model,
    )
    from tests.unit.test_v024_signal_model_runtime import _security_signals

    inputs, signals, signal_id = _security_signals(tmp_path)
    request = ModelRunRequest(
        "aligned-ridge",
        "ridge_cross_sectional_regression",
        (signal_id,),
        target_key="forward_rank_h5",
        training_preset_key="expanding_daily_ridge_alpha1_v1",
    )
    original = ModelRuntime().run(inputs, signals, request)
    prepared = original.training_context
    rows = pd.DataFrame(
        {
            "decision_id": pd.to_datetime(prepared.row_sessions).date,
            "security_sid": prepared.row_security_sids,
            "known_at": pd.to_datetime(prepared.feature_known_at, utc=True),
            signal_id: prepared.features[:, 0],
        }
    )
    aligned = run_aligned_supervised_model(inputs, request, rows, input_fingerprint="b" * 64)
    np.testing.assert_allclose(
        aligned.training_context.target_values, prepared.target_values, equal_nan=True
    )
    np.testing.assert_allclose(aligned.scores.score, original.scores.score, equal_nan=True)
    assert aligned.stats.predicted_row_count > 0
    # Changing external feature values changes predictions/identity, never the investment outcomes.
    rows[signal_id] = rows[signal_id] * -1
    changed = run_aligned_supervised_model(inputs, request, rows, input_fingerprint="c" * 64)
    np.testing.assert_allclose(
        changed.training_context.target_values, prepared.target_values, equal_nan=True
    )
    assert changed.score_fingerprint != aligned.score_fingerprint
    rows["known_at"] = rows.known_at + pd.Timedelta(days=10)
    with pytest.raises(ValueError, match="not_known_at_cutoff"):
        run_aligned_supervised_model(inputs, request, rows, input_fingerprint="c" * 64)


@pytest.mark.parametrize("mode", ["timing", "cross_sectional", "combined"])
def test_full_runner_explicit_external_source_single_investment(tmp_path, mode):
    from datetime import timedelta

    from style_rotation.experiment.framework_inputs import FrameworkInputResolver
    from style_rotation.experiment.framework_runtime import run_framework_experiment
    from style_rotation.experiment.run_context import RunContextService
    from style_rotation.factor.materialization import FactorMaterializationService
    from style_rotation.signal.materialization import SignalMaterializationService
    from tests.unit.test_v025_framework_inputs import ROOT, Boundary, _Publisher, _window

    boundary = Boundary()
    boundary.inputs = fixture()[1]
    contexts = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    doc = draft()
    doc["branches"][0]["frequencies"] = ["daily"]
    doc["branches"][0]["rule"]["minimum_reference_observations"] = 3
    chain = deepcopy(doc["branches"][0]["signals"])
    chain["output"] = {
        "method": "explicit_security_mapping",
        "axis": "investment_security",
        "mappings": [{"source_subject_key": "fixture-0", "investment_security_key": "fixture-1"}],
    }
    cross = {
        "framework": "cross_sectional",
        "signals": chain,
        "top_k": 1,
        "allocation": "equal_weight_selected",
        "frequencies": ["daily"],
    }
    if mode == "cross_sectional":
        doc["branches"] = [cross]
    elif mode == "combined":
        doc["branches"].append(cross)
    result = run_framework_experiment(
        FrameworkExperimentSelection.model_validate(doc),
        window=_window(),
        resolver=FrameworkInputResolver(boundary, contexts),
        contexts=contexts,
        factors=FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors"),
        signals=SignalMaterializationService(cache_root=tmp_path / "signals"),
        maximum_signal_age=timedelta(days=3),
    )
    assert len(result.targets) == 1 and len(result.backtests) == 2
    allowed = str(
        next(s.security_sid for s in boundary.pool.asset_states if s.security_key == "fixture-1")
    )
    assert result.targets[0].plan.decisions
    assert all(
        {sid for sid, w in d.target.asset_weights if w > 0} <= {allowed}
        for d in result.targets[0].plan.decisions
    )
    if mode == "combined":
        doc["branches"].reverse()
        repeated = run_framework_experiment(
            FrameworkExperimentSelection.model_validate(doc),
            window=_window(),
            resolver=FrameworkInputResolver(boundary, contexts),
            contexts=contexts,
            factors=FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors"),
            signals=SignalMaterializationService(cache_root=tmp_path / "signals"),
            maximum_signal_age=timedelta(days=3),
        )
        assert repeated.input_fingerprint == result.input_fingerprint
        assert repeated.targets[0].plan.fingerprint == result.targets[0].plan.fingerprint


def test_pending_factor_history_is_not_a_missing_qualified_score():
    from style_rotation.experiment.framework_runtime import factor_ready_subjects
    from style_rotation.strategy.framework_runtime import cross_sectional_eligible
    doc, inputs, scores = fixture()
    days = list(daily_decision_calendar(inputs).decision_id)
    ready = factor_ready_subjects(inputs, days, 2)
    assert not ready[days[0]]
    assert ready[days[2]]
    frame = scores["cross_sectional"].loc[scores["cross_sectional"].decision_id == days[0]].copy()
    frame["factor_history_ready"] = False
    frame["score"] = float("nan")
    assert not cross_sectional_eligible(inputs, days[0], frame)
    frame["factor_history_ready"] = True
    assert cross_sectional_eligible(inputs, days[0], frame)


def test_manual_buffer_preserves_cross_selection_through_zero_timing_exposure():
    doc, bundle, scores = fixture()
    doc["branches"][0]["frequencies"] = ["daily"]
    doc["branches"][0]["triggered_target_exposure_percent"] = 0
    doc["branches"][1]["frequencies"] = ["daily"]
    doc["branches"][1]["holding_buffer_rank"] = 2
    cross = scores["cross_sectional"]
    days = sorted(
        d for d in cross.decision_id.unique() if d >= bundle.context.window.requested_start
    )
    last = sorted(cross.security_sid.unique())[-1]
    cross["score"] = [
        2.0 if (sid == last) == (day == days[0]) else 1.0
        for day, sid in zip(cross.decision_id, cross.security_sid, strict=True)
    ]
    result = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores,
        input_fingerprint="a" * 64,
    )[0]
    assert all(set(weights) == {last} for weights in result.trace.base_asset_weights if weights)
    assert any(d.target.cash_weight == 1 for d in result.plan.decisions)
    doc["branches"][1]["holding_buffer_rank"] = None
    unbuffered = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores,
        input_fingerprint="a" * 64,
    )[0]
    assert result.plan.fingerprint != unbuffered.plan.fingerprint
    assert any(set(weights) != {last} for weights in unbuffered.trace.base_asset_weights if weights)


@pytest.mark.parametrize("limit", [0, -1, 1.5, True])
def test_manual_buffer_contract_rejects_invalid_rank(limit):
    doc, _, _ = fixture()
    doc["branches"][1]["holding_buffer_rank"] = limit
    with pytest.raises(ValueError):
        FrameworkExperimentSelection.model_validate(doc)


def test_manual_buffer_contract_rejects_limit_below_k():
    doc, _, _ = fixture()
    doc["branches"][1].update(top_k=20, holding_buffer_rank=19)
    with pytest.raises(ValueError, match="holding_buffer_rank_must_be_at_least_top_k"):
        FrameworkExperimentSelection.model_validate(doc)


def test_cross_boundary_ties_share_one_slot_between_two_assets():
    doc, bundle, scores = fixture()
    doc["branches"] = doc["branches"][1:]
    doc["branches"][0]["frequencies"] = ["daily"]
    scores["cross_sectional"]["score"] = 1.0
    result = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle,
        {"cross_sectional": scores["cross_sectional"]}, input_fingerprint="a" * 64,
    )[0]
    assert result.plan.decisions
    for decision in result.plan.decisions:
        assert len(decision.target.asset_weights) == 2
        assert all(weight == Decimal(".5") for _, weight in decision.target.asset_weights)
