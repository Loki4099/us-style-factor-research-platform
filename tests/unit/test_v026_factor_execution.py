from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.factor_selection_migration import preview_factor_selection_migration
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.experiment.framework_inputs import FrameworkInputResolver
from style_rotation.experiment.framework_runtime import (
    prepare_framework_execution,
    run_framework_experiment,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit import test_v026_factor_data as factor_data
from tests.unit.test_v025_strategy_framework_contract import experiment

ROOT = factor_data.ROOT
system = factor_data.system


def selection(system, *, family="flat_equal_weight_mean", timing=True):
    doc = experiment()
    doc["schema_version"] = "v0.26.framework_experiment.v1"
    doc["investment"] = system[3].model_dump(mode="json")
    risk = doc["branches"][0]
    risk["frequencies"] = ["weekly"]
    risk["rule"]["minimum_reference_observations"] = 20
    risk["signals"] = {
        "factors": [{"signal_key": "market", "factor_id": "context.RSP_SPY_REL_LOGRET_63"}],
        "model": {"family_key": "single_signal_identity", "ordered_signal_keys": ["market"]},
        "output": "market_scalar",
    }
    model = {"family_key": family, "ordered_signal_keys": ["asset", "market"]}
    if family not in {"flat_equal_weight_mean", "hierarchical_weighted_mean"}:
        preset = next(
            p for p in current_research_method_registry().training_presets if p.model_key == family
        )
        model.update(training_preset_key=preset.preset_key, target_key="forward_rank_h5")
    cross = {
        "framework": "cross_sectional",
        "frequencies": ["weekly"],
        "top_k": 1,
        "holding_buffer_rank": 2,
        "allocation": "equal_weight_selected",
        "signals": {
            "factors": [
                {
                    "signal_key": "asset",
                    "factor_id": "core.total_return.w5",
                    "transforms": [{"transform": "cs_zscore"}],
                },
                {"signal_key": "market", "factor_id": "context.RSP_SPY_REL_LOGRET_63"},
            ],
            "model": model,
            "output": "investment_security",
        },
    }
    doc["branches"] = [cross, risk] if timing else [cross]
    for branch in doc["branches"]:
        for key in ("parameter_preset_key", "training_preset_key", "target_key"):
            branch["signals"]["model"].setdefault(key, None)
    return FactorExperimentSelection.model_validate(doc)


def runtime(system, tmp_path):
    service, boundary, _, _, sessions, _ = system
    window = ResolvedRunWindow(
        requested_start=sessions[1265].date(),
        requested_end=sessions[-1].date(),
        input_history_start=sessions[0].date(),
        first_factor_ready_session=sessions[63].date(),
        first_model_prediction_session=sessions[1265].date(),
        first_decision_session=sessions[1265].date(),
        first_execution_session=sessions[1266].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    contexts = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    return dict(
        window=window,
        resolver=FrameworkInputResolver(boundary, contexts),
        contexts=contexts,
        factors=service._factors,
        owned_data=service,
        signals=SignalMaterializationService(cache_root=tmp_path / "signals"),
        maximum_signal_age=timedelta(days=5),
    )


@pytest.mark.parametrize("family", ["ridge_cross_sectional_regression", "lightgbm_regression"])
def test_mixed_features_enter_real_supervised_runtime_without_erasing_market(
    system, tmp_path, family
):
    # Resolve the installed registry's LightGBM family without introducing a new preset.
    if family == "lightgbm_regression":
        family = next(
            p.model_key
            for p in current_research_method_registry().training_presets
            if "lightgbm" in p.model_key
        )
    prepared = prepare_framework_execution(
        selection(system, family=family), **runtime(system, tmp_path)
    )
    model = prepared.trained_models["cross_sectional"]
    context = model.training_context
    matrix = pd.DataFrame({"day": context.row_sessions, "market": context.features[:, 1]})
    assert matrix.groupby("day").market.nunique().max() == 1
    assert matrix.market.dropna().nunique() > 30
    assert np.nanstd(context.features[:, 1]) > 0
    assert model.stats.predicted_row_count > 0
    assert model.fitted_states
    assert prepared.scores["timing"].security_sid.unique().tolist() == ["portfolio"]
    source = system[2]
    log_ratio = np.log(
        source["equal_weight_benchmark"].close_adj / source["benchmark_market"].close_adj
    )
    expected = pd.Series((log_ratio - log_ratio.shift(63)).to_numpy(), index=system[4].date)
    np.testing.assert_allclose(
        matrix.market, pd.to_datetime(matrix.day).dt.date.map(expected), equal_nan=True, atol=1e-12
    )


def test_combined_and_independent_timing_use_shared_backtest_engine(system, tmp_path):
    for role in ("valuation_market", "benchmark_market"):
        system[2][role]["open_adj"] = system[2][role].close_adj
    args = runtime(system, tmp_path)
    chosen = selection(system)
    result = run_framework_experiment(chosen, **args)
    assert not result.branch_failures
    assert len(result.targets) == 1 and len(result.backtests) == 2
    assert result.promotion_allowed
    assert all(d.execution_session > d.decision_session for d in result.targets[0].plan.decisions)
    only_timing = chosen.model_copy(update={"branches": (chosen.branches[1],)})
    timing = run_framework_experiment(only_timing, **args)
    assert not timing.branch_failures and len(timing.backtests) == 2
    assert all(len(d.target.asset_weights) == 2 for d in timing.targets[0].plan.decisions)


@pytest.mark.parametrize(
    "factor", ["context.RSP_SPY_REL_LOGRET_63", "market.spy.realized_volatility.w60"]
)
def test_market_rank_is_rejected_before_reading_data(system, tmp_path, factor):
    doc = selection(system).model_dump(mode="json")
    doc["branches"][0]["signals"]["factors"][1].update(
        factor_id=factor,
        transforms=[{"transform": "cs_zscore"}],
    )
    before = system[1].calls
    with pytest.raises(ValueError, match="market_factor_cannot"):
        prepare_framework_execution(
            FactorExperimentSelection.model_validate(doc), **runtime(system, tmp_path)
        )
    assert system[1].calls == before


def test_fixed_preset_timing_and_asset_mean_and_dimension_snapshot(system, tmp_path):
    doc = selection(system, family="hierarchical_weighted_mean").model_dump(mode="json")
    cross = doc["branches"][0]["signals"]
    cross["model_dimension_keys"] = ["trend_momentum", "risk"]
    cross["dimension_policy"] = "v025_snapshot"
    doc["branches"][1]["signals"]["factors"][0]["factor_id"] = "market.spy.realized_volatility.w60"
    args = runtime(system, tmp_path)
    first = prepare_framework_execution(FactorExperimentSelection.model_validate(doc), **args)
    assert first.scores["timing"].score.notna().sum() > 1000
    # Equal-weight asset timing shares the same aligned features and model recipe.
    mean = deepcopy(doc)
    mean["branches"][1]["signals"] = deepcopy(cross)
    mean["branches"][1]["signals"]["output"] = "equal_weight_analysis_assets"
    second = prepare_framework_execution(FactorExperimentSelection.model_validate(mean), **args)
    expected = second.scores["cross_sectional"].groupby("decision_id").score.mean()
    actual = second.scores["timing"].set_index("decision_id").score
    np.testing.assert_allclose(actual, expected, equal_nan=True)
    assert first.identity != second.identity


def test_supervised_timing_fails_before_materialization(system, tmp_path):
    chosen = selection(system, family="ridge_cross_sectional_regression")
    doc = chosen.model_dump(mode="json")
    doc["branches"][1]["signals"]["model"] = dict(
        doc["branches"][0]["signals"]["model"],
        ordered_signal_keys=["market"],
    )
    before = system[1].calls
    with pytest.raises(ValueError, match="portfolio_target_requires"):
        prepare_framework_execution(
            FactorExperimentSelection.model_validate(doc), **runtime(system, tmp_path)
        )
    assert before == system[1].calls


def test_future_market_revision_does_not_change_past_model_predictions(system, tmp_path):
    chosen = selection(system, family="ridge_cross_sectional_regression")
    args = runtime(system, tmp_path)
    before = prepare_framework_execution(chosen, **args)
    service, boundary, frames, investment, sessions, _ = system
    frames["equal_weight_benchmark"].loc[1399, "close_adj"] *= 1.1
    pool = boundary.pools[investment.activation_channel]
    boundary.pools[investment.activation_channel] = replace(
        pool,
        bindings=tuple(
            replace(
                b,
                dataset_revision_id=uuid5(NAMESPACE_URL, "s3-future-rsp-revision"),
                revision_fingerprint="f" * 64,
            )
            if b.dataset_role == "equal_weight_benchmark"
            else b
            for b in pool.bindings
        ),
    )
    after = prepare_framework_execution(chosen, **args)
    assert before.identity != after.identity
    for branch in ("cross_sectional", "timing"):
        left, right = before.scores[branch], after.scores[branch]
        pd.testing.assert_frame_equal(
            left.loc[left.decision_id < sessions[-1].date()].reset_index(drop=True),
            right.loc[right.decision_id < sessions[-1].date()].reset_index(drop=True),
        )
    assert before.scores["timing"].score.iloc[-1] != after.scores["timing"].score.iloc[-1]


def test_frozen_grouping_survives_catalog_reclassification(system, tmp_path):
    chosen = selection(system, family="hierarchical_weighted_mean", timing=False)
    doc = chosen.model_dump(mode="json")
    chain = doc["branches"][0]["signals"]
    chain["factors"].append({"signal_key": "slow", "factor_id": "core.total_return.w20"})
    chain["model"]["ordered_signal_keys"].append("slow")
    chain["model_dimension_keys"] = ["trend_momentum", "risk", "trend_momentum"]
    chain["dimension_policy"] = "v025_snapshot"
    chosen = FactorExperimentSelection.model_validate(doc)
    args = runtime(system, tmp_path)
    before = prepare_framework_execution(chosen, **args)
    service = system[0]
    service._catalog = service.catalog.model_copy(
        update={
            "entries": tuple(
                e.model_copy(update={"category": "volume_liquidity"})
                if e.factor_id == "core.total_return.w20"
                else e
                for e in service.catalog.entries
            )
        }
    )
    after = prepare_framework_execution(chosen, **args)
    assert before.identity == after.identity
    pd.testing.assert_frame_equal(before.scores["cross_sectional"], after.scores["cross_sectional"])
    chain.pop("model_dimension_keys")
    chain["dimension_policy"] = "catalog_v026"
    current = prepare_framework_execution(FactorExperimentSelection.model_validate(doc), **args)
    assert current.identity != after.identity
    assert not np.allclose(
        current.scores["cross_sectional"].score.fillna(0),
        after.scores["cross_sectional"].score.fillna(0),
    )


def test_market_is_aligned_before_broadcast_at_earlier_investment_cutoff(
    system, tmp_path, monkeypatch
):
    from style_rotation.experiment import factor_execution

    chosen = selection(system)
    args = runtime(system, tmp_path)
    normal = prepare_framework_execution(chosen, **args)
    original = factor_execution.daily_decision_calendar

    def earlier(inputs):
        calendar = original(inputs)
        calendar["cutoff_at"] -= pd.Timedelta(hours=14)
        return calendar

    monkeypatch.setattr(factor_execution, "daily_decision_calendar", earlier)
    shifted = prepare_framework_execution(chosen, **args)
    np.testing.assert_allclose(
        shifted.scores["timing"].score.iloc[1:],
        normal.scores["timing"].score.iloc[:-1],
        equal_nan=True,
    )
    cuts = earlier(shifted.investment).set_index("decision_id").cutoff_at
    for frame in shifted.scores.values():
        assert (frame.known_at <= frame.decision_id.map(cuts)).all()


def test_migrated_hierarchical_strategy_preserves_v025_scores_and_execution(system, tmp_path):
    for role in ("valuation_market", "benchmark_market"):
        system[2][role]["open_adj"] = system[2][role].close_adj
    doc = selection(system, family="hierarchical_weighted_mean", timing=False).model_dump(
        mode="json"
    )
    doc["schema_version"] = "v0.25.framework_experiment.v1"
    chain = doc["branches"][0]["signals"]
    chain.pop("model_dimension_keys")
    chain.pop("dimension_policy")
    chain["sources"] = [
        {
            "source_key": "assets",
            "source_kind": "ohlcv",
            "activation_channel": system[3].activation_channel,
            "dataset_role": "valuation_market",
            "selection": system[3].selection.model_dump(mode="json"),
        }
    ]
    chain["factors"] = [
        {"signal_key": key, "source_key": "assets", "definition_id": factor, "transforms": []}
        for key, factor in (
            ("fast", "core.total_return.w5"),
            ("slow", "core.total_return.w20"),
            ("risk", "core.realized_volatility.w60"),
        )
    ]
    chain["model"]["ordered_signal_keys"] = ["risk", "fast", "slow"]
    chain["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    old = FrameworkExperimentSelection.model_validate(doc)
    receipt = preview_factor_selection_migration(old, system[0].catalog)
    assert receipt.selection.branches[0].signals.model_dimension_keys == (
        "risk",
        "trend_momentum",
        "trend_momentum",
    )
    args = runtime(system, tmp_path)
    before = run_framework_experiment(old, **args)
    after = run_framework_experiment(receipt.selection, **args)
    assert not before.branch_failures and not after.branch_failures
    first = args["window"].requested_start
    left, right = before.daily_scores["cross_sectional"], after.daily_scores["cross_sectional"]
    keys = ["decision_id", "security_sid"]
    np.testing.assert_allclose(
        left.loc[left.decision_id >= first].sort_values(keys).score,
        right.loc[right.decision_id >= first].sort_values(keys).score,
    )
    for a, b in zip(before.backtests, after.backtests, strict=True):
        np.testing.assert_allclose(a.daily_path.net_nav, b.daily_path.net_nav)


def test_pinned_factor_plan_does_not_resolve_new_heads_or_rebuild_plan(
    system, tmp_path, monkeypatch
):
    from style_rotation.experiment.framework_inputs import FrameworkInputSnapshot

    selected = selection(system)
    args = runtime(system, tmp_path)
    data, boundary = system[:2]
    window = args["window"]
    pools = dict(boundary.pools)
    ids = tuple(sorted({f.factor_id for b in selected.branches for f in b.signals.factors}))
    plan = data.resolve(
        ids,
        investment=selected.investment,
        start=window.input_history_start,
        end=window.result_end_session,
        pinned_pools=pools,
    )
    original = boundary.resolve

    def fixed_only(**kwargs):
        assert kwargs.get("asset_pool_revision_id") is not None
        return original(**kwargs)

    def no_plan(*args, **kwargs):
        pytest.fail("factor plan was re-resolved")

    monkeypatch.setattr(boundary, "resolve", fixed_only)
    monkeypatch.setattr(data, "resolve", no_plan)
    prepared = prepare_framework_execution(
        selected,
        **args,
        owned_plan=plan,
        input_snapshot=FrameworkInputSnapshot(tuple(pools.values())),
    )
    assert prepared.scores
    from dataclasses import replace

    with pytest.raises(ValueError, match="pinned_plan_scope_differs"):
        prepare_framework_execution(
            selected,
            **args,
            owned_plan=replace(plan, groups=()),
            input_snapshot=FrameworkInputSnapshot(tuple(pools.values())),
        )
