from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from uuid import UUID, uuid4

import pandas as pd
import pytest

from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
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


def test_partial_cross_scores_are_usable_with_explicit_coverage_warning():
    doc, bundle, scores = fixture()
    missing_sid = str(bundle.context.available_security_sids[0])
    scores["cross_sectional"].loc[
        scores["cross_sectional"].security_sid == missing_sid, "score"
    ] = float("nan")
    plans = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, scores,
        input_fingerprint="a" * 64,
    )
    trace = plans[0].trace
    warnings = trace.loc[trace.cross_sectional_due]
    assert not warnings.empty
    assert all("partial_score_coverage" in w for w in warnings.selection_warnings)
    assert all(s == [missing_sid] for s in warnings.missing_score_security_sids)
    assert (warnings.selection_rankable_count == 1).all()
    scores["cross_sectional"]["score"] = float("nan")
    with pytest.raises(ValueError, match="no_rankable_scores"):
        build_framework_targets(
            FrameworkExperimentSelection.model_validate(doc), bundle, scores,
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
    # A later low-risk signal restores exposure without resetting the cross buffer.
    recovered_scores = {key: frame.copy() for key, frame in scores.items()}
    timing = recovered_scores["timing"]
    timing.loc[
        timing.decision_id == result.plan.decisions[-1].decision_session, "score"
    ] = -100.0
    recovered = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), bundle, recovered_scores,
        input_fingerprint="a" * 64,
    )[0]
    assert any(d.target.cash_weight == 1 for d in recovered.plan.decisions[:-1])
    assert recovered.plan.decisions[-1].target.cash_weight < 1
    assert {str(sid) for sid, weight in recovered.plan.decisions[-1].target.asset_weights
            if weight > 0} == {last}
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


@pytest.mark.parametrize(
    ("environment", "market", "family", "currency", "calendar"),
    [
        ("us_sp500_stock_v1", "US", "stock", "USD", "XNYS"),
        ("us_etf_v1", "US", "etf", "USD", "XNYS"),
        ("cn_domestic_equity_etf_v1", "CN", "etf", "CNY", "XSHG"),
    ],
)
@pytest.mark.parametrize("mode", ["cross_sectional", "timing", "combined"])
def test_framework_three_modes_execute_under_investment_market_environment(
    environment, market, family, currency, calendar, mode,
):
    doc, original, scores = fixture()
    frames = {role: original.frame(role) for role in original.roles}
    frames["calendar"]["calendar_key"] = calendar
    states = tuple(
        replace(s, market_key=market, instrument_family=family,
                currency=currency, calendar_key=calendar)
        for s in original.context.security_asset_states
    )
    updates = dict(
        market_execution_environment_key=environment,
        market_keys=(market,), instrument_families=(family,),
        currencies=(currency,), calendar_keys=(calendar,), security_asset_states=states,
    )
    identity = {
        **original.context.identity_document(), **updates,
        "security_asset_states": tuple(s.identity_document() for s in states),
    }
    context = replace(original.context, **updates, run_context_id=sha256_hexdigest(identity))
    inputs = ResolvedRunInputs(context=context, frames=frames)
    doc["branches"] = [
        b for b in doc["branches"] if mode == "combined" or b["framework"] == mode
    ]
    for branch in doc["branches"]:
        branch["frequencies"] = ["daily"]
    plans = build_framework_targets(
        FrameworkExperimentSelection.model_validate(doc), inputs,
        {b["framework"]: scores[b["framework"]] for b in doc["branches"]},
        input_fingerprint="a" * 64,
    )
    for cost in ("standard_10bps_per_side", "stress_20bps_per_side"):
        result = run_investment_target_plan(
            inputs, plans[0].plan, BacktestRunRequest(uuid4(), cost)
        )
        assert not result.daily_path.empty
        assert (result.daily_path.net_nav > 0).all()
        assert (result.daily_path.reserve_weight >= -1e-12).all()
    wrong_key = "us_etf_v1" if environment != "us_etf_v1" else "cn_domestic_equity_etf_v1"
    wrong = replace(
        context, market_execution_environment_key=wrong_key,
        run_context_id=sha256_hexdigest({
            **context.identity_document(), "market_execution_environment_key": wrong_key,
        }),
    )
    with pytest.raises(ValueError, match="differs_from_resolved_asset_scope"):
        run_investment_target_plan(
            ResolvedRunInputs(context=wrong, frames=frames),
            replace(plans[0].plan, run_context_id=wrong.run_context_id),
            BacktestRunRequest(uuid4(), "standard_10bps_per_side"),
        )


@pytest.mark.parametrize("cost_bps", [10.0, 20.0])
def test_unconstrained_cross_execution_matches_legacy_daily_nav_and_costs(cost_bps):
    from types import SimpleNamespace

    from style_rotation.catalog.research_methods import current_research_method_registry
    from style_rotation.experiment.backtest_runtime import (
        _benchmark_panel,
        _market_panel,
        _result_sessions,
        _simulate,
    )
    from style_rotation.strategy.runtime import _build_decision

    doc, bundle, scores = fixture()
    doc["branches"] = doc["branches"][1:]
    doc["branches"][0]["frequencies"] = ["daily"]
    selected = FrameworkExperimentSelection.model_validate(doc)
    plan = build_framework_targets(selected, bundle, {"cross_sectional": scores["cross_sectional"]},
                                   input_fingerprint="a" * 64)[0].plan
    definitions = current_research_method_registry().strategies
    definition = next(d for d in definitions
                      if bundle.context.instrument_families[0] in d.applicable_instrument_families)
    old_decisions = []
    previous = frozenset()
    for decision in plan.decisions:
        frame = scores["cross_sectional"].loc[
            scores["cross_sectional"].decision_id == decision.decision_session
        ].copy()
        frame["missing_reason"] = None
        old = _build_decision(
            frame, eligible=frozenset(bundle.context.available_security_sids),
            previous=previous, definition=definition, target_k=1, research_mode="exploratory",
            selection_buffer="none", decision_session=decision.decision_session,
            execution_session=decision.execution_session,
            security_by_text={str(s): s for s in bundle.context.available_security_sids},
        )
        assert {str(p.security_sid): p.target_weight for p in old.positions} == {
            sid: float(w) for sid, w in decision.target.asset_weights
        }
        old_decisions.append(old)
        previous = frozenset(p.security_sid for p in old.positions)
    shared = dict(
        context=bundle.context,
        sessions=_result_sessions(bundle.frame("calendar"), context=bundle.context, strategy=None),
        market=_market_panel(bundle._execution_market_view()),
        benchmark=_benchmark_panel(bundle.frame("benchmark_market")),
        cost_bps=cost_bps, experiment_run_id=uuid4(), defense=None, reserve_rates=None,
        settlement_currency=bundle.context.currencies[0],
    )
    old = _simulate(**shared, strategy=SimpleNamespace(
        target_dataset_id=plan.target_id, decisions=tuple(old_decisions),
    ))
    new = _simulate(**shared, strategy=None, target_plan=plan)
    for left, right in zip(old, new, strict=True):
        pd.testing.assert_frame_equal(left, right, check_exact=False, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("blocked_reason", [
    "temporary_halt", "cn_price_limit_down_at_open", "cn_t1_security_not_sellable",
])
def test_exact_target_preserves_frozen_asset_and_scales_new_buys(blocked_reason):
    from datetime import date
    from types import SimpleNamespace

    from style_rotation.experiment.backtest_runtime import _market_panel, _timing_execution_target
    from style_rotation.experiment.execution_constraints import build_execution_constraint_index
    from style_rotation.strategy.market_timing import OverlayTarget, TimingTargetDecision
    from tests.unit.test_v024_defense_and_execution_constraints import _eligibility

    a, c, d = (uuid4() for _ in range(3))
    states = tuple(
        replace(
            _eligibility(sid), market_key="CN", instrument_family="etf",
            currency="CNY", calendar_key="XSHG",
            is_tradable=not (sid == a and blocked_reason == "temporary_halt"),
            reason_codes=(blocked_reason,) if sid == a else (),
            valuation_state="frozen_last_legal_close" if sid == a else
                "system_total_return_close_available",
        ) for sid in (a, c, d)
    )
    context = SimpleNamespace(
        market_execution_environment_key="cn_domestic_equity_etf_v1",
        security_asset_states=states, lifecycle_events=(),
    )
    session = date(2024, 2, 1)
    target = OverlayTarget(
        tuple(sorted(((str(c), Decimal(".5")), (str(d), Decimal(".5"))))),
        Decimal(0), Decimal(1),
    )
    decision = TimingTargetDecision(date(2024, 1, 31), session, date(2024, 1, 31),
                                    True, False, target)
    market = _market_panel(pd.DataFrame([
        {"security_sid": str(s), "session_date": session, "open_adj": 1., "close_adj": 1.}
        for s in (a, c, d)
    ]))
    weights, _, reasons = _timing_execution_target(
        context=context, market=market, session=session, decision=decision,
        pretrade_weights={str(a): .4},
        context_index=build_execution_constraint_index(context),
    )
    assert weights == pytest.approx({str(a): .4, str(c): .3, str(d): .3})
    assert "pending_sell_order" in reasons
    assert "pending_buy_insufficient_cash_after_frozen_exit" in reasons
    assert decision.target == target  # The pending intent is never rewritten.

    restored = SimpleNamespace(
        market_execution_environment_key="cn_domestic_equity_etf_v1",
        security_asset_states=tuple(
            replace(s, is_tradable=True, reason_codes=(),
                    valuation_state="system_total_return_close_available") for s in states
        ),
        lifecycle_events=(),
    )
    retry_session = date(2024, 2, 2)
    retry_market = _market_panel(pd.DataFrame([
        {"security_sid": str(s), "session_date": retry_session,
         "open_adj": 1., "close_adj": 1.} for s in (a, c, d)
    ]))
    completed, shortfall, retry_reasons = _timing_execution_target(
        context=restored, market=retry_market, session=retry_session, decision=decision,
        pretrade_weights=weights, context_index=build_execution_constraint_index(restored),
    )
    assert completed == pytest.approx({str(c): .5, str(d): .5})
    assert shortfall == 0
    assert not retry_reasons


def test_cn_limit_up_exact_order_waits_then_fills_without_reselection():
    from datetime import date
    from types import SimpleNamespace

    from style_rotation.experiment.backtest_runtime import _market_panel, _timing_execution_target
    from style_rotation.experiment.execution_constraints import build_execution_constraint_index
    from style_rotation.strategy.market_timing import OverlayTarget, TimingTargetDecision
    from tests.unit.test_v024_defense_and_execution_constraints import _eligibility

    selected, fallback = uuid4(), uuid4()
    states = tuple(
        replace(_eligibility(s), market_key="CN", instrument_family="etf",
                currency="CNY", calendar_key="XSHG",
                reason_codes=("cn_price_limit_up_at_open",) if s == selected else ())
        for s in (selected, fallback)
    )
    context = SimpleNamespace(market_execution_environment_key="cn_domestic_equity_etf_v1",
                              security_asset_states=states, lifecycle_events=())
    day, retry = date(2024, 2, 1), date(2024, 2, 2)
    decision = TimingTargetDecision(
        date(2024, 1, 31), day, date(2024, 1, 31), True, False,
        OverlayTarget(((str(selected), Decimal(1)),), Decimal(0), Decimal(1)),
    )
    market = _market_panel(pd.DataFrame([
        {"security_sid": str(s), "session_date": d, "open_adj": 1., "close_adj": 1.}
        for s in (selected, fallback) for d in (day, retry)
    ]))
    weights, shortfall, reasons = _timing_execution_target(
        context=context, market=market, session=day, decision=decision,
        pretrade_weights={}, context_index=build_execution_constraint_index(context),
    )
    assert weights == {} and shortfall == 1 and "pending_buy_order" in reasons
    context.security_asset_states = tuple(replace(s, reason_codes=()) for s in states)
    weights, shortfall, reasons = _timing_execution_target(
        context=context, market=market, session=retry, decision=decision,
        pretrade_weights=weights, context_index=build_execution_constraint_index(context),
    )
    assert weights == {str(selected): 1.0}
    assert not reasons and shortfall == 0


def test_tied_selection_float_conversion_closes_budget_without_changing_members():
    import numpy as np

    from style_rotation.strategy.framework_runtime import _close_full_investment_budget
    from style_rotation.strategy.runtime import select_ranked_targets

    sids = [str(uuid4()) for _ in range(21)]
    _, positions = select_ranked_targets(
        rankable_sids=np.array(sids),
        rankable_values=np.array([float(i + 1) for i in range(15)] + [0.0] * 6),
        previous=frozenset(), target_k=20, buffer_rank=30,
        security_by_text={sid: UUID(sid) for sid in sids},
    )
    converted = {str(p.security_sid): Decimal(str(p.slot_share)) / 20 for p in positions}
    assert sum(converted.values()) > 1  # 5/6 tie shares round upward as floats.
    closed = _close_full_investment_budget(converted)
    assert set(closed) == set(sids)
    assert sum(closed.values()) == 1
    assert all(abs(closed[sid] - converted[sid]) < Decimal("1e-15") for sid in sids)
    with pytest.raises(ValueError, match="framework_selection_budget_invalid"):
        _close_full_investment_budget({sids[0]: Decimal("1.01")})
