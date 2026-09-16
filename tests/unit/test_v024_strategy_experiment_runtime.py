from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolDatasetBinding,
    ResolvedAssetPool,
)
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    BacktestRuntime,
    BacktestRuntimeError,
    BacktestRuntimeResult,
)
from style_rotation.experiment.evaluation_runtime import (
    EvaluationRuntime,
    _rate_curve,
    _risk_free_returns,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
    RunInputLoadDiagnostic,
    RunInputLoadResult,
)
from style_rotation.experiment.runtime import (
    ExperimentBranchRequest,
    ExperimentCancelled,
    ExperimentPipelineResult,
    ExperimentPlan,
    ExperimentProgressEvent,
    ExperimentRuntime,
    ExperimentRuntimeError,
    ExperimentStageError,
    ExperimentTaskScheduler,
)
from style_rotation.experiment.schedule import DecisionScheduleService, ScheduleKey
from style_rotation.experiment.session import ExperimentTaskControl
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationResult,
)
from style_rotation.model.runtime import (
    ColumnarTrainingContext,
    ModelExecutionStats,
    ModelRunRequest,
    ModelRuntimeResult,
    PreparedModelRun,
)
from style_rotation.signal.materialization import SignalMaterializationResult
from style_rotation.signal.views import CompiledSignalView
from style_rotation.strategy.runtime import (
    StrategyRunRequest,
    StrategyRuntime,
    StrategyRuntimeError,
    StrategyRuntimeResult,
    _build_decision,
    _ranking_population,
    _require_defense_scope,
)

ROOT = Path(__file__).resolve().parents[2]


class _Boundary:
    def __init__(self, pool: ResolvedAssetPool) -> None:
        self.pool = pool

    def resolve(self, **_: object) -> ResolvedAssetPool:
        return self.pool



@pytest.mark.parametrize(
    ("scores_values", "previous_indices", "buffer", "expected"),
    [
        ([5, 4, 4, 2, 1], (), "none", {0: 0.5, 1: 0.25, 2: 0.25}),
        ([5, 4, 3, 2, 1], (2,), "half_k", {0: 0.5, 2: 0.5}),
        ([5, 4, 3, 2, 1], (3,), "half_k", {0: 0.5, 1: 0.5}),
        ([5, 4, 3, 2, 1], (2,), "none", {0: 0.5, 1: 0.5}),
        ([5, 4, 4, 2, 1], (1, 2), "half_k", {1: 0.5, 2: 0.5}),
    ],
)
@pytest.mark.parametrize("reverse_input", [False, True])
def test_legacy_buffer_and_boundary_ties_preserve_target_weights(
    scores_values: list[int],
    previous_indices: tuple[int, ...],
    buffer: str,
    expected: dict[int, float],
    reverse_input: bool,
) -> None:
    security_sids = tuple(uuid.UUID(int=i + 1) for i in range(len(scores_values)))
    scores = pd.DataFrame(
        {
            "security_sid": [str(item) for item in security_sids],
            "score": scores_values,
            "missing_reason": None,
        }
    )
    if reverse_input:
        scores = scores.iloc[::-1]
    decision = _build_decision(
        scores,
        eligible=frozenset(security_sids),
        previous=frozenset(security_sids[i] for i in previous_indices),
        definition=next(
            item
            for item in current_research_method_registry().strategies
            if item.variant_key == "cross_section_rank_top_k_large_cap"
        ),
        target_k=2,
        research_mode="exploratory",
        selection_buffer=buffer,
        decision_session=date(2026, 1, 2),
        execution_session=date(2026, 1, 5),
        security_by_text={str(item): item for item in security_sids},
    )
    assert {p.security_sid: p.target_weight for p in decision.positions} == pytest.approx(
        {security_sids[i]: weight for i, weight in expected.items()}
    )
    assert sum(p.slot_share for p in decision.positions) == pytest.approx(2.0)
    assert len(decision.candidates) == len(security_sids)
    for position in decision.positions:
        assert position.retained_by_buffer == (
            buffer == "half_k" and security_sids.index(position.security_sid) in previous_indices
        )

def test_exploratory_top_k_accepts_an_exact_k_custom_asset_subset() -> None:
    security_sids = tuple(uuid.uuid4() for _ in range(10))
    scores = pd.DataFrame(
        {
            "security_sid": [str(item) for item in security_sids],
            "score": np.arange(10, dtype=float),
            "missing_reason": None,
        }
    )

    decision = _build_decision(
        scores,
        eligible=frozenset(security_sids),
        previous=frozenset(),
        definition=next(
            item
            for item in current_research_method_registry().strategies
            if item.variant_key == "cross_section_rank_top_k_large_cap"
        ),
        target_k=10,
        research_mode="exploratory",
        selection_buffer="half_k",
        decision_session=date(2026, 1, 2),
        execution_session=date(2026, 1, 5),
        security_by_text={str(item): item for item in security_sids},
    )

    assert decision.eligible_count == 10
    assert decision.rankable_count == 10
    assert len(decision.positions) == 10


def test_formal_etf_rule_accepts_four_rankable_assets_out_of_six_for_top3() -> None:
    security_sids = tuple(uuid.uuid4() for _ in range(6))
    scores = pd.DataFrame(
        {
            "security_sid": [str(item) for item in security_sids],
            "score": [6.0, 5.0, 4.0, 3.0, np.nan, np.nan],
            "missing_reason": [None, None, None, None, "division_by_zero", "missing_input"],
        }
    )

    decision = _build_decision(
        scores,
        eligible=frozenset(security_sids),
        previous=frozenset(),
        definition=next(
            item
            for item in current_research_method_registry().strategies
            if item.variant_key == "cross_section_rank_top_k_etf"
        ),
        target_k=3,
        research_mode="formal",
        selection_buffer="none",
        decision_session=date(2026, 1, 2),
        execution_session=date(2026, 1, 5),
        security_by_text={str(item): item for item in security_sids},
    )

    assert decision.eligible_count == 6
    assert decision.rankable_count == 4
    assert decision.coverage_ratio == pytest.approx(4 / 6)
    assert len(decision.positions) == 3


def test_dynamic_ranking_population_waits_for_new_member_factor_history() -> None:
    ready, pending = uuid.uuid4(), uuid.uuid4()
    scores = pd.DataFrame(
        {
            "security_sid": [str(ready), str(pending)],
            "score": [0.5, np.nan],
            "missing_reason": [None, "insufficient_history"],
        }
    )

    dynamic_scores, dynamic_eligible = _ranking_population(
        scores,
        eligible=frozenset({ready, pending}),
        asset_selection_mode="all_pool",
        security_text={ready: str(ready), pending: str(pending)},
    )
    strict_scores, strict_eligible = _ranking_population(
        scores,
        eligible=frozenset({ready, pending}),
        asset_selection_mode="subset",
        security_text={ready: str(ready), pending: str(pending)},
    )

    assert list(dynamic_scores["security_sid"]) == [str(ready)]
    assert dynamic_eligible == frozenset({ready})
    assert len(strict_scores) == 2
    assert strict_eligible == frozenset({ready, pending})


def test_weekly_and_monthly_share_one_daily_model_result_and_complete_backtests() -> None:
    inputs, model = _fixture()
    schedules = DecisionScheduleService()
    weekly = schedules.build(inputs, schedule_key="weekly")
    monthly = schedules.build(inputs, schedule_key="monthly")

    assert weekly.schedule_id != monthly.schedule_id
    assert schedules.build(inputs, schedule_key="monthly").reused is True
    assert len(weekly.decisions) > len(monthly.decisions) >= 2

    strategy_runtime = StrategyRuntime()
    weekly_target = strategy_runtime.build_targets(
        inputs.context,
        model,
        weekly,
        _strategy_request("weekly"),
    )
    monthly_target = strategy_runtime.build_targets(
        inputs.context,
        model,
        monthly,
        _strategy_request("monthly"),
    )
    assert weekly_target.source_score_dataset_id == monthly_target.source_score_dataset_id
    assert weekly_target.source_training_context_id == monthly_target.source_training_context_id
    assert monthly_target.schedule.frequency == "monthly"

    backtests = BacktestRuntime()
    weekly_result = backtests.run(
        inputs,
        weekly_target,
        BacktestRunRequest(
            weekly_target.request.cell_request_id,
            "standard_10bps_per_side",
        ),
    )
    monthly_result = backtests.run(
        inputs,
        monthly_target,
        BacktestRunRequest(
            monthly_target.request.cell_request_id,
            "standard_10bps_per_side",
        ),
    )
    assert weekly_result.stats.decision_count == len(weekly.decisions)
    assert monthly_result.stats.decision_count == len(monthly.decisions)
    assert np.isfinite(monthly_result.daily_path["net_nav"]).all()
    assert (
        monthly_result.daily_path["session_date"].iloc[-1]
        == inputs.context.window.result_end_session
    )
    evaluations = EvaluationRuntime()
    evaluation = evaluations.evaluate(inputs, monthly_result)
    assert evaluation.quality_status == "passed"
    full_metrics = evaluation.metrics.loc[evaluation.metrics["window_key"].eq("full_history")]
    assert set(full_metrics["metric_key"]) == {
        "cagr",
        "cagr_spread",
        "sharpe_ratio",
        "maximum_drawdown",
    }
    sharpe = full_metrics.loc[full_metrics["metric_key"].eq("sharpe_ratio")].iloc[0]
    assert sharpe["reason_code"] is None
    assert np.isfinite(sharpe["value"])
    assert evaluations.evaluate(inputs, monthly_result).reused is True
    assert evaluations.evict_run_context(inputs.context.run_context_id)
    assert evaluations.evaluate(inputs, monthly_result).reused is False


def test_cost_sensitivity_reuses_gross_path_semantics() -> None:
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    runtime = BacktestRuntime()
    standard = runtime.run(
        inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )
    stress = runtime.run(
        inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "stress_20bps_per_side"),
    )
    assert np.allclose(standard.daily_path["gross_nav"], stress.daily_path["gross_nav"])
    assert stress.daily_path["net_nav"].iloc[-1] < standard.daily_path["net_nav"].iloc[-1]
    assert standard.stats.input_panel_reused is False
    assert stress.stats.input_panel_reused is True
    assert standard.stats.gross_path_reused is False
    assert stress.stats.gross_path_reused is True
    baseline = standard.daily_path.iloc[0]
    assert baseline["session_date"] == inputs.context.window.requested_start
    assert baseline[["gross_nav", "net_nav", "benchmark_nav"]].tolist() == [
        1.0,
        1.0,
        1.0,
    ]
    assert baseline[
        [
            "buy_notional_fraction",
            "sell_notional_fraction",
            "gross_traded_fraction",
            "transaction_cost_fraction",
        ]
    ].tolist() == [0.0, 0.0, 0.0, 0.0]
    before_first_execution = standard.daily_path.loc[
        standard.daily_path["session_date"].lt(target.decisions[0].execution_session)
    ]
    assert len(before_first_execution) > 1
    assert before_first_execution[["gross_nav", "net_nav"]].eq(1.0).all().all()
    assert before_first_execution["reserve_weight"].eq(1.0).all()
    assert before_first_execution["gross_traded_fraction"].eq(0.0).all()
    assert before_first_execution["benchmark_nav"].iloc[0] == 1.0
    assert before_first_execution["benchmark_nav"].iloc[-1] != 1.0
    assert set(standard.daily_path["strategy_target_id"]) == {str(target.target_dataset_id)}
    assert standard.trades["execution_session"].min() == target.decisions[0].execution_session

    assert runtime.evict_run_context(inputs.context.run_context_id)
    rebuilt = runtime.run(
        inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )
    assert rebuilt.reused is False
    assert rebuilt.stats.input_panel_reused is False
    assert rebuilt.stats.gross_path_reused is False


def test_sharpe_rate_axis_uses_interval_start_and_act_365_simple_accrual() -> None:
    frame = pd.DataFrame(
        {
            "series_key": ["dgs3mo_daily", "dgs3mo_daily"],
            "observation_date": [date(2024, 1, 1), date(2024, 1, 3)],
            "available_date": [date(2024, 1, 2), date(2024, 1, 4)],
            "annual_rate_percent": [3.65, 7.30],
        }
    )
    sessions = pd.Series([date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 8)])

    returns, reason = _risk_free_returns(
        sessions,
        _rate_curve(frame, series_key="dgs3mo_daily"),
        baseline_date=date(2024, 1, 2),
    )

    assert reason is None
    assert returns is not None
    assert returns.tolist() == pytest.approx([0.0, 0.0001, 0.0005])


def test_backtest_requires_bars_only_for_held_or_traded_securities() -> None:
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    execution_market = inputs.execution_market()
    held = {item.security_sid for decision in target.decisions for item in decision.positions}
    never_held = next(
        str(value) for value in inputs.context.available_security_sids if value not in held
    )
    first_session = target.decisions[0].execution_session
    execution_market = execution_market.loc[
        ~(
            execution_market["security_sid"].astype(str).eq(never_held)
            & pd.to_datetime(execution_market["session_date"]).dt.date.eq(first_session)
        )
    ]
    sparse_inputs = ResolvedRunInputs(
        context=inputs.context,
        frames={
            "benchmark_market": inputs.frame("benchmark_market"),
            "calendar": inputs.frame("calendar"),
            "valuation_market": inputs.frame("valuation_market"),
        },
        execution_market=execution_market,
    )
    result = BacktestRuntime().run(
        sparse_inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )
    assert not result.daily_path.empty


def test_backtest_fails_closed_when_a_held_security_loses_valuation() -> None:
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    held = str(target.decisions[0].positions[0].security_sid)
    missing_session = schedule.decisions[0].execution_session
    execution_market = inputs.execution_market()
    execution_market = execution_market.loc[
        ~(
            execution_market["security_sid"].astype(str).eq(held)
            & pd.to_datetime(execution_market["session_date"]).dt.date.eq(missing_session)
        )
    ]
    broken = ResolvedRunInputs(
        context=inputs.context,
        frames={
            "benchmark_market": inputs.frame("benchmark_market"),
            "calendar": inputs.frame("calendar"),
            "valuation_market": inputs.frame("valuation_market"),
        },
        execution_market=execution_market,
    )
    with pytest.raises(
        BacktestRuntimeError,
        match="backtest_held_or_traded_security_is_unpriced",
    ):
        BacktestRuntime().run(
            broken,
            target,
            BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
        )


def test_removed_member_is_not_selectable_but_can_be_valued_and_sold() -> None:
    inputs, model = _fixture()
    removed = next(
        item for item in inputs.context.security_asset_states if item.effective_to is not None
    )
    assert (
        not inputs.frame("valuation_market")
        .loc[
            lambda frame: (
                frame["security_sid"].astype(str).eq(str(removed.security_sid))
                & pd.to_datetime(frame["session_date"]).dt.date.ge(removed.effective_to)
            )
        ]
        .shape[0]
    )
    assert (
        inputs.execution_market()
        .loc[
            lambda frame: (
                frame["security_sid"].astype(str).eq(str(removed.security_sid))
                & pd.to_datetime(frame["session_date"]).dt.date.ge(removed.effective_to)
            )
        ]
        .shape[0]
    )

    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    result = BacktestRuntime().run(
        inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )
    exits = result.trades.loc[
        result.trades["security_sid"].eq(str(removed.security_sid))
        & result.trades["side"].eq("sell")
    ]
    assert not exits.empty
    assert exits["execution_session"].min() >= removed.effective_to


def test_removed_member_with_temporary_price_gap_is_frozen_then_sold() -> None:
    inputs, model = _fixture()
    removed = next(
        item for item in inputs.context.security_asset_states if item.effective_to is not None
    )
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context,
        model,
        schedule,
        _strategy_request("monthly"),
    )
    baseline = BacktestRuntime().run(
        inputs,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )
    baseline_exits = baseline.trades.loc[
        baseline.trades["security_sid"].eq(str(removed.security_sid))
        & baseline.trades["side"].eq("sell")
    ]
    original_exit = baseline_exits["execution_session"].min()

    execution_market = inputs.execution_market()
    execution_market = execution_market.loc[
        ~(
            execution_market["security_sid"].astype(str).eq(str(removed.security_sid))
            & pd.to_datetime(execution_market["session_date"]).dt.date.eq(original_exit)
        )
    ]
    gapped = ResolvedRunInputs(
        context=inputs.context,
        frames={
            "benchmark_market": inputs.frame("benchmark_market"),
            "calendar": inputs.frame("calendar"),
            "valuation_market": inputs.frame("valuation_market"),
        },
        execution_market=execution_market,
    )
    result = BacktestRuntime().run(
        gapped,
        target,
        BacktestRunRequest(target.request.cell_request_id, "standard_10bps_per_side"),
    )

    exits = result.trades.loc[
        result.trades["security_sid"].eq(str(removed.security_sid))
        & result.trades["side"].eq("sell")
    ]
    assert exits["execution_session"].min() > original_exit
    gap_row = result.daily_path.loc[
        pd.to_datetime(result.daily_path["session_date"]).dt.date.eq(original_exit)
    ].iloc[0]
    assert gap_row["frozen_position_count"] >= 1
    assert "pending_sell_order" in gap_row["execution_constraint_reason"]
    assert (
        "removed_member_temporary_missing_market_bar"
        in gap_row["execution_constraint_reason"]
    )


def test_strategy_accepts_the_only_v024_defense_and_has_no_stop_axes() -> None:
    fields = set(StrategyRunRequest.__dataclass_fields__)
    assert not {"stop_loss", "take_profit", "trailing_stop"} & fields
    enabled = StrategyRunRequest(
        cell_request_id=uuid.uuid4(),
        strategy_member_id="strategy",
        model_member_id="model",
        variant_key="cross_section_rank_top_k_etf",
        preset_key="k1",
        research_mode="formal",
        defense_variant_key="rsp_spy63_relative_strength_defense",
    )
    assert enabled.defense_variant_key == "rsp_spy63_relative_strength_defense"
    with pytest.raises(StrategyRuntimeError, match="defense"):
        StrategyRunRequest(
            cell_request_id=uuid.uuid4(),
            strategy_member_id="strategy",
            model_member_id="model",
            variant_key="cross_section_rank_top_k_etf",
            preset_key="k1",
            research_mode="formal",
            defense_variant_key="p00",  # type: ignore[arg-type]
        )


def test_strategy_runtime_rejects_rsp_spy63_defense_for_the_us_etf_environment() -> None:
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="weekly")

    with pytest.raises(
        StrategyRuntimeError,
        match="strategy_defense_does_not_support_run_context",
    ):
        StrategyRuntime().build_targets(
            inputs.context,
            model,
            schedule,
            replace(
                _strategy_request("weekly"),
                defense_variant_key="rsp_spy63_relative_strength_defense",
            ),
        )


@pytest.mark.parametrize(
    "universe_key",
    ["sp500_historical_free_research", "sp500_current_production"],
)
def test_rsp_spy63_scope_accepts_both_sp500_publication_lanes(
    universe_key: str,
) -> None:
    context = SimpleNamespace(
        market_keys=("US",),
        instrument_families=("stock",),
        universe_key=universe_key,
    )

    _require_defense_scope(  # type: ignore[arg-type]
        context,
        "rsp_spy63_relative_strength_defense",
    )


def test_unified_runtime_runs_shared_upstream_once_before_schedule_branches(
    tmp_path: Path,
) -> None:
    runtime, plan, factors, signals, models = _pipeline_fixture(tmp_path)
    events: list[ExperimentProgressEvent] = []
    result = runtime.run(plan, on_progress=events.append)

    assert factors.call_count == 1
    assert signals.call_count == 1
    assert models.call_count == 1
    assert len(result.models) == 1
    assert {item.schedule_key for item in result.schedules} == {"weekly", "monthly"}
    assert {item.backtest.strategy.schedule.schedule_key for item in result.cells} == {
        "weekly",
        "monthly",
    }
    assert sum(item.strategy.reused for item in result.cells) == 2
    assert sum(item.backtest.stats.gross_path_reused for item in result.cells) == 2
    for schedule_key in ("weekly", "monthly"):
        siblings = tuple(
            item.strategy
            for item in result.cells
            if item.strategy.schedule.schedule_key == schedule_key
        )
        assert len({item.target_dataset_id for item in siblings}) == 1
        assert len({item.target_fingerprint for item in siblings}) == 1
        assert all("experiment_run_id" not in item.targets for item in siblings)
        assert all(
            set(item.targets["strategy_target_id"].astype(str)) == {str(item.target_dataset_id)}
            for item in siblings
        )
        assert all(
            set(item.targets["decision_schedule_id"].astype(str))
            == {str(item.schedule.schedule_id)}
            for item in siblings
        )
    completed = [item.stage_key for item in events if item.status == "completed"]
    assert completed[-2:] == ["evaluate_results", "evaluate_results"]
    assert not [item for item in events if item.status == "failed"]
    assert set(ExperimentProgressEvent.__dataclass_fields__) == {
        "experiment_run_id",
        "stage_key",
        "completed_units",
        "total_units",
        "status",
        "updated_at",
    }


def test_final_run_identity_is_late_bound_and_not_a_compile_time_cell_id(
    tmp_path: Path,
) -> None:
    runtime, plan, *_ = _pipeline_fixture(tmp_path)
    events: list[ExperimentProgressEvent] = []

    assert "cell_request_id" in ExperimentBranchRequest.__dataclass_fields__
    assert "experiment_run_id" not in ExperimentBranchRequest.__dataclass_fields__
    result = runtime.run(plan, on_progress=events.append)

    cell_request_ids = {item.cell_request_id for item in plan.branches}
    experiment_run_ids = {item.experiment_run_id for item in result.cells}
    assert len(experiment_run_ids) == len(plan.branches)
    assert not experiment_run_ids & cell_request_ids
    assert all(
        item.experiment_run_id is None
        for item in events
        if item.stage_key not in {"simulate_backtest", "evaluate_results"}
    )


def test_failed_branch_preserves_independent_siblings_and_forbids_promotion(
    tmp_path: Path,
) -> None:
    runtime, plan, *_ = _pipeline_fixture(
        tmp_path,
        backtests=_OneBranchFailureBacktest(),
    )
    scheduler = ExperimentTaskScheduler(runtime)
    try:
        scheduler.submit(plan)
        snapshot = scheduler.wait(plan.task_id, timeout=10.0)
        assert snapshot.status == "incomplete"
        assert snapshot.result is not None
        assert len(snapshot.result.cells) == len(plan.branches) - 1
        assert len(snapshot.result.branch_failures) == 1
        failure = snapshot.result.branch_failures[0]
        assert failure.stage_key == "simulate_backtest"
        assert failure.blocked_stages == ("evaluate_results",)
        assert failure.experiment_run_id is not None
        assert snapshot.promotion_allowed is False
        assert snapshot.retry_available is False
        assert {item.backtest.request.cost_profile_key for item in snapshot.result.cells} >= {
            "standard_10bps_per_side",
            "stress_20bps_per_side",
        }
    finally:
        scheduler.close()


def test_scheduler_retains_backend_state_until_session_release(tmp_path: Path) -> None:
    runtime, plan, *_ = _pipeline_fixture(tmp_path)
    scheduler = ExperimentTaskScheduler(runtime)
    try:
        submitted = scheduler.submit(plan)
        assert submitted.status in {"queued", "running"}
        completed = scheduler.wait(plan.task_id, timeout=10.0)
        revisited = scheduler.get(plan.task_id)
        assert completed.status == revisited.status == "completed"
        assert revisited.result is not None
        assert revisited.events
        assert scheduler.submit(plan).status == "completed"
        scheduler.release(plan.task_id)
        with pytest.raises(LookupError):
            scheduler.get(plan.task_id)
    finally:
        scheduler.close()


def test_scheduler_rejects_competing_execution_lanes(tmp_path: Path) -> None:
    runtime, *_ = _pipeline_fixture(tmp_path)
    with pytest.raises(ValueError, match="serial execution lane"):
        ExperimentTaskScheduler(runtime, maximum_concurrent_tasks=2)


def test_scheduler_retries_only_bounded_transient_failures_with_same_plan(
    tmp_path: Path,
) -> None:
    _, plan, *_ = _pipeline_fixture(tmp_path)
    runtime = _InjectedFailureRuntime(
        ExperimentStageError(
            stage_key="resolve_inputs",
            last_completed_stage=None,
            run_context_id="a" * 64,
            cause=TimeoutError("database read timed out"),
        )
    )
    scheduler = ExperimentTaskScheduler(cast(ExperimentRuntime, runtime))
    try:
        scheduler.submit(plan)
        failed = scheduler.wait(plan.task_id, timeout=10.0)
        assert failed.status == "failed"
        assert failed.attempt_count == 1
        assert failed.retry_available is True
        assert failed.failure is not None
        assert failed.failure.kind == "infrastructure"
        assert failed.failure.stage_key == "resolve_inputs"

        scheduler.retry(plan.task_id)
        completed = scheduler.wait(plan.task_id, timeout=10.0)
        assert completed.status == "completed"
        assert completed.attempt_count == completed.maximum_attempts == 2
        assert completed.retry_available is False
        assert [item.status for item in completed.attempts] == ["failed", "completed"]
        assert runtime.plan_fingerprints == [plan.fingerprint, plan.fingerprint]
    finally:
        scheduler.close()


def test_scheduler_rejects_retry_for_contract_failure(tmp_path: Path) -> None:
    _, plan, *_ = _pipeline_fixture(tmp_path)
    runtime = _InjectedFailureRuntime(
        ExperimentStageError(
            stage_key="resolve_or_materialize_factors",
            last_completed_stage="resolve_window",
            run_context_id="b" * 64,
            cause=ValueError("monthly_input_contract_failed"),
        )
    )
    scheduler = ExperimentTaskScheduler(cast(ExperimentRuntime, runtime))
    try:
        scheduler.submit(plan)
        failed = scheduler.wait(plan.task_id, timeout=10.0)
        assert failed.failure is not None
        assert failed.failure.kind == "contract_validation"
        assert failed.failure.retryable is False
        assert failed.failure.last_completed_stage == "resolve_window"
        with pytest.raises(ExperimentRuntimeError, match="retry_is_not_available"):
            scheduler.retry(plan.task_id)
    finally:
        scheduler.close()


def test_scheduler_cancels_queued_work_without_starting_an_attempt(tmp_path: Path) -> None:
    _, first_plan, *_ = _pipeline_fixture(tmp_path)
    second_plan = replace(first_plan, task_id=uuid.uuid4())
    runtime = _BlockingRuntime()
    scheduler = ExperimentTaskScheduler(cast(ExperimentRuntime, runtime))
    try:
        scheduler.submit(first_plan)
        assert runtime.started.wait(timeout=2.0)
        scheduler.submit(second_plan)
        cancelled = scheduler.cancel(second_plan.task_id)
        assert cancelled.status == "cancelled"
        assert cancelled.cancellation_requested is True
        assert cancelled.attempt_count == 0
        assert cancelled.retry_available is True

        runtime.release.set()
        assert scheduler.wait(first_plan.task_id, timeout=10.0).status == "completed"
        scheduler.retry(second_plan.task_id)
        assert scheduler.wait(second_plan.task_id, timeout=10.0).status == "completed"
    finally:
        runtime.release.set()
        scheduler.close()


def test_task_control_owns_compiled_plan_and_idempotent_task_by_actor(
    tmp_path: Path,
) -> None:
    runtime, plan, *_ = _pipeline_fixture(tmp_path)
    scheduler = ExperimentTaskScheduler(runtime)
    control = ExperimentTaskControl(scheduler)
    idempotency_key = uuid.uuid4()
    try:
        compiled = control.register(plan, actor_key="local")
        submitted = control.submit(
            compiled.compiled_experiment_id,
            actor_key="local",
            idempotency_key=idempotency_key,
        )
        replayed = control.submit(
            compiled.compiled_experiment_id,
            actor_key="local",
            idempotency_key=idempotency_key,
        )
        assert replayed.task_id == submitted.task_id
        other = control.register(
            replace(
                plan,
                factor_request=FactorMaterializationRequest(
                    definition_ids=("core.total_return.w20",)
                ),
            ),
            actor_key="local",
        )
        with pytest.raises(
            ExperimentRuntimeError,
            match="experiment_submission_idempotency_key_was_reused",
        ):
            control.submit(
                other.compiled_experiment_id,
                actor_key="local",
                idempotency_key=idempotency_key,
            )
        completed = scheduler.wait(submitted.task_id, timeout=10.0)
        assert control.get(submitted.task_id, actor_key="local").status == "completed"
        assert completed.revision > 0
        with pytest.raises(LookupError):
            control.get(submitted.task_id, actor_key="another-actor")
        control.release(submitted.task_id, actor_key="local")
        with pytest.raises(LookupError):
            control.get(submitted.task_id, actor_key="local")
        with pytest.raises(LookupError):
            control.submit(
                compiled.compiled_experiment_id,
                actor_key="local",
                idempotency_key=uuid.uuid4(),
            )
    finally:
        control.close()


def test_runtime_cancels_only_at_a_stage_boundary(tmp_path: Path) -> None:
    runtime, plan, *_ = _pipeline_fixture(tmp_path)
    events: list[ExperimentProgressEvent] = []
    with pytest.raises(ExperimentCancelled):
        runtime.run(
            plan,
            on_progress=events.append,
            cancellation_requested=lambda: True,
        )
    assert events
    assert {item.stage_key for item in events} == {"resolve_inputs"}
    assert {item.status for item in events} == {"cancelled"}


def test_experiment_plan_requires_primary_and_stress_costs(tmp_path: Path) -> None:
    _, plan, *_ = _pipeline_fixture(tmp_path)
    primary_only = tuple(
        branch for branch in plan.branches if branch.cost_profile_key == "standard_10bps_per_side"
    )
    with pytest.raises(ExperimentRuntimeError, match="cost_sensitivity"):
        replace(plan, branches=primary_only)


def _strategy_request(schedule: str) -> StrategyRunRequest:
    return StrategyRunRequest(
        cell_request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"experiment:{schedule}"),
        strategy_member_id=f"strategy:{schedule}",
        model_member_id="shared-model",
        variant_key="cross_section_rank_top_k_etf",
        preset_key="k1",
        research_mode="formal",
    )


def _fixture() -> tuple[ResolvedRunInputs, ModelRuntimeResult]:
    sessions = pd.bdate_range("2024-01-02", periods=70)
    pool = _pool(sessions[0].date(), sessions[-1].date())
    window = ResolvedRunWindow(
        requested_start=sessions[3].date(),
        requested_end=sessions[-1].date(),
        input_history_start=sessions[0].date(),
        first_factor_ready_session=sessions[1].date(),
        first_model_prediction_session=sessions[2].date(),
        first_decision_session=sessions[3].date(),
        first_execution_session=sessions[4].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    initial = RunContextService(
        _Boundary(pool),
        project_root=ROOT,
        data_root=ROOT / "data",
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel=pool.activation_channel,
            window=window,
            factor_dataset_ids=(),
        )
    )
    assert initial.market_execution_environment_key == "us_etf_v1"
    context = initial.bind_factor_dataset_ids((uuid.uuid5(uuid.NAMESPACE_URL, "factor"),))
    calendar = pd.DataFrame(
        {
            "calendar_key": "XNYS",
            "session_date": sessions,
            "open_at_utc": pd.to_datetime(sessions).tz_localize("UTC")
            + pd.Timedelta(hours=14, minutes=30),
            "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC") + pd.Timedelta(hours=21),
        }
    )
    ordinal = np.arange(len(sessions), dtype=np.float64)
    market_parts: list[pd.DataFrame] = []
    score_rows: list[dict[str, object]] = []
    score_dataset_id = uuid.uuid5(uuid.NAMESPACE_URL, "shared-score")
    asset_states = {item.security_sid: item for item in context.security_asset_states}
    for offset, security_sid in enumerate(context.available_security_sids):
        item = asset_states[security_sid]
        active = sessions >= pd.Timestamp(item.effective_from or sessions[0].date())
        active_sessions = sessions[active]
        close = 80.0 + offset * 3.0 + ordinal[active] * (0.03 + 0.002 * offset)
        market_parts.append(
            pd.DataFrame(
                {
                    "security_sid": str(security_sid),
                    "session_date": active_sessions,
                    "open_adj": close * 0.998,
                    "close_adj": close,
                }
            )
        )
        for session in active_sessions[active_sessions >= sessions[2]]:
            base_score = 100.0 if item.effective_to is not None else float(offset)
            score_rows.append(
                {
                    "score_dataset_id": str(score_dataset_id),
                    "model_member_id": "shared-model",
                    "security_sid": str(security_sid),
                    "session_date": session,
                    "score": base_score + float(session.dayofyear) / 10000.0,
                    "missing_reason": None,
                    "known_at": session.tz_localize("UTC") + pd.Timedelta(hours=21),
                }
            )
    market = pd.concat(market_parts, ignore_index=True)
    selection_parts: list[pd.DataFrame] = []
    for item in context.security_asset_states:
        sessions_for_row = pd.to_datetime(market["session_date"]).dt.date
        mask = market["security_sid"].astype(str).eq(str(item.security_sid))
        if item.effective_from is not None:
            mask &= sessions_for_row >= item.effective_from
        if item.effective_to is not None:
            mask &= sessions_for_row < item.effective_to
        selection_parts.append(market.loc[mask])
    selection_market = pd.concat(selection_parts, ignore_index=True)
    benchmark_sid = next(
        str(item.security_sid)
        for item in context.security_asset_states
        if item.security_key == "v024:spy"
    )
    benchmark_market = market.loc[market["security_sid"].astype(str).eq(benchmark_sid)].reset_index(
        drop=True
    )
    inputs = ResolvedRunInputs(
        context=context,
        frames={
            "benchmark_market": benchmark_market,
            "calendar": calendar,
            "valuation_market": selection_market,
        },
        execution_market=market,
    )
    model_request = ModelRunRequest(
        model_member_id="shared-model",
        family_key="identity",
        ordered_signal_definition_ids=("signal",),
    )
    training_context = ColumnarTrainingContext(
        training_context_id=uuid.uuid5(uuid.NAMESPACE_URL, "training-context"),
        training_context_fingerprint=sha256_hexdigest({"training": "context"}),
        model_member_id="shared-model",
        family_key="identity",
        feature_schema_id=sha256_hexdigest({"feature": "schema"}),
        population_policy_id=sha256_hexdigest({"population": "fixture"}),
        source_signal_dataset_id=uuid.uuid5(uuid.NAMESPACE_URL, "signal-dataset"),
        ordered_signal_definition_ids=("signal",),
        sessions=tuple(item.date() for item in sessions),
        row_sessions=np.array([], dtype="datetime64[D]"),
        row_session_ordinals=np.array([], dtype=np.int32),
        row_security_sids=np.array([], dtype=object),
        features=np.empty((0, 1), dtype=np.float64),
        feature_known_at=np.array([], dtype="datetime64[ns]"),
        feature_missing_reasons=np.array([], dtype=object),
        target_values=None,
        target_exit_ordinals=None,
    )
    model = ModelRuntimeResult(
        score_dataset_id=score_dataset_id,
        score_fingerprint=sha256_hexdigest({"score": "fixture"}),
        signal_materialization_id=sha256_hexdigest({"signal": "materialization"}),
        request=model_request,
        training_context=training_context,
        scores=pd.DataFrame(score_rows),
        fitted_states=(),
        folds=(),
        stats=ModelExecutionStats(0.0, 0.0, 0.0, 0, 1, 0, 0, len(score_rows), False),
    )
    return inputs, model


def _pool(start: date, end: date) -> ResolvedAssetPool:
    sids = tuple(uuid.uuid5(uuid.NAMESPACE_URL, f"strategy-etf:{index}") for index in range(5))
    bindings = tuple(
        AssetPoolDatasetBinding(
            dataset_role=role,
            data_category=(
                "trading_calendar_session" if role == "calendar" else "daily_ohlcv_market_bar"
            ),
            dataset_key="calendar_session" if role == "calendar" else "market_daily_bar",
            dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"strategy-dataset:{role}"),
            revision_fingerprint=sha256_hexdigest({"role": role}),
            quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"strategy-quality:{role}"),
            coverage_start=start,
            coverage_end=end,
        )
        for role in ("benchmark_market", "calendar", "valuation_market")
    )
    asset_states = tuple(
        AssetPoolAssetState(
            security_sid=sid,
            listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"listing:{sid}"),
            security_key="v024:spy" if index == 0 else f"v024:etf-{index}",
            name=f"ETF {index}",
            market_key="US",
            instrument_family="etf",
            venue_mic="XNYS",
            currency="USD",
            calendar_key="XNYS",
            effective_from=start,
            effective_to=(start + timedelta(days=65) if index == 4 else None),
            observed_at=None,
            data_admitted=True,
            reason_codes=(),
        )
        for index, sid in enumerate(sids)
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "strategy-pool"),
        profile="research_backtest",
        activation_channel="strategy_fixture",
        head_generation=1,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "strategy-universe"),
        universe_key="strategy_fixture",
        membership_mode="fixed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "strategy-membership"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "strategy-bindings"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "strategy-gate"),
        knowledge_cutoff_at=datetime(2026, 9, 4, tzinfo=UTC),
        coverage_start=start,
        coverage_end=end,
        release_fingerprint=sha256_hexdigest({"pool": "strategy"}),
        bindings=bindings,
        asset_states=asset_states,
    )


def _branch(schedule: str, cost: str) -> ExperimentBranchRequest:
    return ExperimentBranchRequest(
        cell_request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"pipeline:{schedule}:{cost}"),
        model_member_id="shared-model",
        strategy_member_id=f"pipeline-strategy:{schedule}",
        schedule_key=cast(ScheduleKey, schedule),
        strategy_variant_key="cross_section_rank_top_k_etf",
        strategy_preset_key="k1",
        research_mode="formal",
        cost_profile_key=cost,
    )


def _pipeline_fixture(
    tmp_path: Path,
    *,
    backtests: object | None = None,
) -> tuple[ExperimentRuntime, ExperimentPlan, _FactorStage, _SignalStage, _ModelStage]:
    inputs, model = _fixture()
    factors = _FactorStage(inputs)
    signals = _SignalStage(inputs, tmp_path)
    models = _ModelStage(model)
    runtime = ExperimentRuntime(
        run_contexts=cast(RunContextService, _RunContexts(inputs)),
        factors=cast(object, factors),  # type: ignore[arg-type]
        signals=cast(object, signals),  # type: ignore[arg-type]
        models=cast(object, models),  # type: ignore[arg-type]
        backtests=(
            cast(object, backtests)  # type: ignore[arg-type]
            if backtests is not None
            else None
        ),
    )
    plan = ExperimentPlan(
        task_id=uuid.uuid5(uuid.NAMESPACE_URL, "shared-experiment-task"),
        run_context_request=RunContextRequest(
            profile="research_backtest",
            activation_channel="strategy_fixture",
            window=inputs.context.window,
            factor_dataset_ids=inputs.context.factor_dataset_ids,
            asset_pool_revision_id=inputs.context.asset_pool_revision_id,
        ),
        factor_request=FactorMaterializationRequest(definition_ids=("core.total_return.w5",)),
        signal_views=(
            cast(
                CompiledSignalView,
                _View(sha256_hexdigest({"view": "shared"})),
            ),
        ),
        model_requests=(model.request,),
        branches=tuple(
            _branch(schedule, cost)
            for schedule in ("weekly", "monthly")
            for cost in ("standard_10bps_per_side", "stress_20bps_per_side")
        ),
    )
    return runtime, plan, factors, signals, models


@dataclass(frozen=True, slots=True)
class _View:
    signal_fingerprint: str


class _RunContexts:
    def __init__(self, inputs: ResolvedRunInputs) -> None:
        self.inputs = inputs

    def resolve(self, _: RunContextRequest):  # type: ignore[no-untyped-def]
        return self.inputs.context

    def load_required_inputs(self, _: object) -> ResolvedRunInputs:
        return self.inputs

    def load_required_inputs_with_diagnostic(
        self,
        _: object,
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> RunInputLoadResult:
        if on_progress is not None:
            on_progress(len(self.inputs.roles), len(self.inputs.roles))
        return RunInputLoadResult(
            inputs=self.inputs,
            diagnostic=RunInputLoadDiagnostic(
                run_context_id=self.inputs.context.run_context_id,
                reused=False,
                loaded_role_count=len(self.inputs.roles),
                total_role_count=len(self.inputs.roles),
                elapsed_seconds=0.0,
            ),
        )

    def evict_required_inputs(self, _: str) -> bool:
        return False


class _InjectedFailureRuntime:
    def __init__(self, failure: Exception) -> None:
        self.failure = failure
        self.plan_fingerprints: list[str] = []

    def run(
        self,
        plan: ExperimentPlan,
        **_: object,
    ) -> ExperimentPipelineResult:
        self.plan_fingerprints.append(plan.fingerprint)
        if len(self.plan_fingerprints) == 1:
            raise self.failure
        return cast(ExperimentPipelineResult, SimpleNamespace(branch_failures=()))

    def evict_inputs(self, _: str) -> bool:
        return False


class _BlockingRuntime:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def run(self, _: ExperimentPlan, **__: object) -> ExperimentPipelineResult:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            if not self.release.wait(timeout=10.0):
                raise TimeoutError("blocking runtime test timed out")
        return cast(ExperimentPipelineResult, SimpleNamespace(branch_failures=()))

    def evict_inputs(self, _: str) -> bool:
        return False


class _OneBranchFailureBacktest:
    def __init__(self) -> None:
        self.delegate = BacktestRuntime()

    def run(
        self,
        inputs: ResolvedRunInputs,
        strategy: StrategyRuntimeResult,
        request: BacktestRunRequest,
        defense: object = None,
    ) -> BacktestRuntimeResult:
        if (
            request.cost_profile_key == "stress_20bps_per_side"
            and strategy.schedule.schedule_key == "monthly"
        ):
            raise BacktestRuntimeError("injected_monthly_stress_branch_failure")
        return self.delegate.run(
            inputs,
            strategy,
            request,
            cast(object, defense),  # type: ignore[arg-type]
        )

    def evict_run_context(self, run_context_id: str) -> bool:
        return self.delegate.evict_run_context(run_context_id)


class _FactorStage:
    def __init__(self, inputs: ResolvedRunInputs) -> None:
        self.call_count = 0
        self.result = FactorMaterializationResult(
            materialization_id=sha256_hexdigest({"factor": "materialization"}),
            factor_registry_fingerprint=sha256_hexdigest({"factor": "registry"}),
            definition_ids=("core.total_return.w5",),
            materialization_start=inputs.context.window.first_factor_ready_session,
            materialization_end=inputs.context.window.result_end_session,
            maximum_relative_history_requirement=5,
            datasets=(),
            context=inputs.context,
            reused=True,
            evaluation_stats=None,
        )

    def materialize(
        self,
        _: ResolvedRunInputs,
        __: FactorMaterializationRequest,
    ) -> FactorMaterializationResult:
        self.call_count += 1
        return self.result


class _SignalStage:
    def __init__(self, inputs: ResolvedRunInputs, tmp_path: Path) -> None:
        self.call_count = 0
        materialization = _FactorStage(inputs).result
        identity = sha256_hexdigest({"signal": "materialization"})
        self.result = SignalMaterializationResult(
            materialization_id=identity,
            dataset_id=uuid.uuid5(uuid.NAMESPACE_URL, "pipeline-signal"),
            cache_directory=tmp_path,
            manifest_path=tmp_path / "manifest.json",
            signal_definition_ids=("signal",),
            source_factor_dataset_ids=inputs.context.factor_dataset_ids,
            materialization_start=inputs.context.window.first_factor_ready_session,
            materialization_end=inputs.context.window.result_end_session,
            security_row_count=1,
            context_row_count=0,
            reused=True,
            factor_materialization=materialization,
        )

    def materialize(self, *_: object, **__: object) -> SignalMaterializationResult:
        self.call_count += 1
        return self.result


class _ModelStage:
    def __init__(self, result: ModelRuntimeResult) -> None:
        self.result = result
        self.call_count = 0

    def prepare(self, *_: object) -> PreparedModelRun:
        self.call_count += 1
        return PreparedModelRun(
            cache_key=sha256_hexdigest({"model": "prepared"}),
            signal_materialization_id=self.result.signal_materialization_id,
            request=self.result.request,
            training_context=self.result.training_context,
            assembly_seconds=0.0,
            shared_batch_reused=False,
        )

    def run_prepared(self, *_: object) -> ModelRuntimeResult:
        return self.result

    def evict_run_context(self, _: str) -> bool:
        return False
