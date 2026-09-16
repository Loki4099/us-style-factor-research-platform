"""The new framework shares the original metrics, window baselines and projection."""

from dataclasses import replace
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from style_rotation.api.result_performance import performance_response
from style_rotation.api.schemas import CurrentExperimentExecutionStats
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    BacktestRuntime,
    InvestmentBacktestResult,
)
from style_rotation.experiment.evaluation_runtime import EvaluationRuntime, EvaluationRuntimeError
from style_rotation.experiment.schedule import DecisionScheduleService
from style_rotation.strategy.runtime import StrategyRuntime
from style_rotation.strategy.target_plan import InvestmentTargetPlan
from tests.unit.test_v024_strategy_experiment_runtime import _fixture, _strategy_request


def legacy_result():
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="monthly")
    target = StrategyRuntime().build_targets(
        inputs.context, model, schedule, _strategy_request("monthly")
    )
    return inputs, BacktestRuntime().run(
        inputs, target, BacktestRunRequest(uuid4(), "standard_10bps_per_side")
    )


@pytest.mark.parametrize("constant", [False, True])
def test_both_frameworks_use_identical_metrics_and_window_carry_in(constant):
    inputs, old = legacy_result()
    dates = pd.bdate_range("2010-01-04", "2025-01-02")
    nav = (
        np.ones(len(dates))
        if constant
        else np.exp(np.arange(len(dates)) * 0.0002 + np.sin(np.arange(len(dates)) / 19) * 0.08)
    )
    frame = pd.DataFrame(
        {
            "session_date": dates.date,
            "gross_nav": nav,
            "net_nav": nav,
            "benchmark_nav": np.ones(len(dates)),
        }
    )
    old = replace(old, daily_path=frame)
    new = InvestmentBacktestResult(
        InvestmentTargetPlan(inputs.context.run_context_id, "a" * 64, ()),
        old.request,
        frame,
        old.trades,
        old.holdings,
    )
    evaluator = EvaluationRuntime()
    previous, current = evaluator.evaluate(inputs, old), evaluator.evaluate(inputs, new)
    pd.testing.assert_frame_equal(previous.windows, current.windows)
    pd.testing.assert_frame_equal(previous.metrics, current.metrics)
    assert (current.windows.availability_status == "eligible").all()
    if constant:
        sharpes = current.metrics.loc[current.metrics.metric_key == "sharpe_ratio"]
        assert sharpes.value.isna().all()
        assert set(sharpes.reason_code) == {"zero_excess_volatility"}
    else:
        window = current.windows.loc[current.windows.window_key == "trailing_1_year"].iloc[0]
        index = list(dates.date).index(window.resolved_start)
        years = (dates.date[-1] - dates.date[index - 1]).days / 365.2425
        expected = (nav[-1] / nav[index - 1]) ** (1 / years) - 1
        metric = current.metrics.loc[
            (current.metrics.window_key == "trailing_1_year")
            & (current.metrics.scope == "strategy")
            & (current.metrics.metric_key == "cagr")
        ]
        assert metric.value.iloc[0] == pytest.approx(expected)
    stats = CurrentExperimentExecutionStats(
        session_count=len(frame),
        decision_count=1,
        trade_count=0,
        unique_traded_security_count=0,
        input_panel_reused=False,
        gross_path_reused=False,
    )
    compact = performance_response(frame, current, stats, max_points=10)
    assert len(compact.series) <= 10
    assert compact.series[0].session_date == dates.date[0]
    assert compact.series[-1].session_date == dates.date[-1]
    full_dd = nav / np.maximum.accumulate(np.r_[1.0, nav])[1:] - 1
    assert min(p.drawdown for p in compact.series) == pytest.approx(full_dd.min())
    assert max(p.net_nav for p in compact.series) == nav.max()
    assert min(p.net_nav for p in compact.series) == nav.min()
    with pytest.raises(EvaluationRuntimeError, match="context_mismatch"):
        evaluator.evaluate(
            inputs, replace(new, target_plan=replace(new.target_plan, run_context_id="b" * 64))
        )
