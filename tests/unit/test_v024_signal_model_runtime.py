from __future__ import annotations

import uuid
from dataclasses import fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import style_rotation.model.runtime as model_runtime
import style_rotation.signal.materialization as signal_materialization
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolDatasetBinding,
    AssetPoolLifecycleEvent,
    ResolvedAssetPool,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
    RunLifecycleEvent,
)
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.model.runtime import (
    ModelRunRequest,
    ModelRuntime,
    _calendar_close_times,
    _calendar_sessions,
    _complete_lifecycle_target_return,
)
from style_rotation.runtime.linear_trainable_aggregation import (
    StandardizedRidgeRegressionAdapter,
)
from style_rotation.runtime.trainable_aggregation import FeatureSchema
from style_rotation.signal.materialization import (
    SignalMaterializationResult,
    SignalMaterializationService,
    load_signal_rows,
)
from style_rotation.signal.views import (
    CrossSectionalRankStep,
    SignalViewCompileRequest,
    SignedViewStep,
    compile_signal_view,
)

ROOT = Path(__file__).resolve().parents[2]


class _Boundary:
    def __init__(self, pool: ResolvedAssetPool) -> None:
        self.pool = pool

    def resolve(self, **_kwargs: object) -> ResolvedAssetPool:
        return self.pool

    def load_dataset(self, *_args: object, **_kwargs: object) -> pd.DataFrame:
        raise AssertionError("fixture already owns resolved frames")


class _Publisher:
    def publish_dataset_revision(
        self,
        manifest: object,
        *,
        knowledge_cutoff_at: object,
        inputs: object,
    ) -> uuid.UUID:
        del knowledge_cutoff_at, inputs
        return uuid.uuid5(uuid.NAMESPACE_URL, f"factor:{manifest.revision_fingerprint}")


def test_model_calendar_uses_common_cn_venue_sessions_and_latest_close() -> None:
    context = _inputs().context
    object.__setattr__(context, "calendar_keys", ("XSHE", "XSHG"))
    first = context.window.first_factor_ready_session
    second = first + timedelta(days=1)
    first_close = pd.Timestamp(first).tz_localize("UTC") + pd.Timedelta(hours=7)
    second_early = pd.Timestamp(second).tz_localize("UTC") + pd.Timedelta(hours=6, minutes=59)
    second_close = pd.Timestamp(second).tz_localize("UTC") + pd.Timedelta(hours=7)
    calendar = pd.DataFrame(
        {
            "calendar_key": ["XSHG", "XSHE", "XSHG", "XSHE"],
            "session_date": [first, first, second, second],
            "close_at_utc": [
                first_close,
                first_close,
                second_early,
                second_close,
            ],
        }
    )

    sessions = _calendar_sessions(calendar, context=context)
    closes = _calendar_close_times(calendar, sessions=sessions, context=context)

    assert sessions == (first, second)
    assert np.array_equal(
        closes,
        np.asarray(
            [
                first_close.tz_localize(None).to_datetime64(),
                second_close.tz_localize(None).to_datetime64(),
            ],
            dtype="datetime64[ns]",
        ),
    )


def test_signal_cache_is_exact_frequency_neutral_and_broadcasts_context_only_in_model(
    tmp_path: Path,
) -> None:
    inputs = _inputs()
    factors = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        inputs,
        FactorMaterializationRequest(definition_ids=("context.SPY_RET_21", "core.total_return.w5")),
    )
    security_view = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="core.total_return.w5",
            asset_type="stock",
            asset_context_fingerprint=inputs.context.asset_pool_release_fingerprint,
            transforms=(CrossSectionalRankStep(),),
        )
    )
    context_view = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="context.SPY_RET_21",
            asset_type="stock",
            asset_context_fingerprint=inputs.context.asset_pool_release_fingerprint,
            transforms=(SignedViewStep(direction=1),),
            broadcast_context=True,
        )
    )
    service = SignalMaterializationService(cache_root=tmp_path / "signals")
    first = service.materialize(factors, signal_views=(security_view, context_view))
    second = service.materialize(factors, signal_views=(security_view, context_view))

    assert first.dataset_id == second.dataset_id
    assert first.reused is False
    assert second.reused is True
    assert "frequency" not in first.manifest_path.read_text(encoding="utf-8")
    security = load_signal_rows(first, axis="security_panel")
    context = load_signal_rows(first, axis="global_context")
    assert "security_sid" in security
    assert "security_sid" not in context
    assert context["signal_definition_id"].nunique() == 1
    assert (security["value"].notna() ^ security["missing_reason"].notna()).all()

    model_context = (
        ModelRuntime()
        .run(
            inputs,
            first,
            ModelRunRequest(
                model_member_id="flat-context-fixture.v1",
                family_key="flat_equal_weight_mean",
                ordered_signal_definition_ids=(
                    security_view.signal_view_id,
                    context_view.signal_view_id,
                ),
            ),
        )
        .training_context
    )
    frame = pd.DataFrame(
        {
            "session": model_context.row_sessions,
            "security": model_context.row_security_sids,
            "context": model_context.features[:, 1],
        }
    )
    assert frame.groupby("session")["context"].nunique(dropna=False).max() == 1


def test_corrupt_signal_cache_fails_closed_instead_of_being_relabelled(
    tmp_path: Path,
) -> None:
    inputs, signals, _signal_id = _security_signals(tmp_path)
    payload = signals.cache_directory / "security-signals.parquet"
    payload.write_bytes(b"corrupt")
    factor_result = signals.factor_materialization
    views = tuple(
        compile_signal_view(
            SignalViewCompileRequest(
                definition_id="core.total_return.w5",
                asset_type="stock",
                asset_context_fingerprint=inputs.context.asset_pool_release_fingerprint,
                transforms=(CrossSectionalRankStep(direction=direction),),
            )
        )
        for direction in (1, -1)
    )

    with pytest.raises(ValueError, match="existing_signal_cache_failed_verification"):
        SignalMaterializationService(cache_root=tmp_path / "signals").materialize(
            factor_result, signal_views=views
        )


@pytest.mark.parametrize(
    ("family_key", "preset_key"),
    [
        (preset.model_key, preset.preset_key)
        for preset in current_research_method_registry().training_presets
    ],
)
def test_every_supervised_model_preset_uses_the_shared_columnar_daily_runtime(
    tmp_path: Path,
    family_key: str,
    preset_key: str,
) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    runtime = ModelRuntime()
    request = ModelRunRequest(
        model_member_id=f"{family_key}.{preset_key}.v1",
        family_key=family_key,
        ordered_signal_definition_ids=(signal_id,),
        target_key="forward_rank_h5",
        training_preset_key=preset_key,
    )

    first = runtime.run(inputs, signals, request)
    reused = runtime.run(inputs, signals, request)

    assert first.reused is False
    assert reused.reused is True
    assert first.score_dataset_id == reused.score_dataset_id
    assert first.stats.fold_count >= 1
    assert first.stats.validated_row_count > 0
    assert first.stats.validation_seconds >= 0
    assert all(state.validation_row_count > 0 for state in first.fitted_states)
    assert all(
        state.validation_mean_squared_error is not None
        and np.isfinite(state.validation_mean_squared_error)
        for state in first.fitted_states
    )
    assert first.stats.predicted_row_count > 0
    assert first.scores["score"].notna().any()
    assert (first.scores["score"].notna() ^ first.scores["missing_reason"].notna()).all()
    assert "frequency" not in {item.name for item in fields(ModelRunRequest)}
    assert "frequency" not in first.training_context.training_context_fingerprint


def test_deterministic_model_families_are_vectorized_and_contract_bound(tmp_path: Path) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    reverse_signal_id = next(value for value in signals.signal_definition_ids if value != signal_id)
    runtime = ModelRuntime()
    requests = (
        ModelRunRequest("identity.v1", "single_signal_identity", (signal_id,)),
        ModelRunRequest("mean.v1", "flat_equal_weight_mean", (signal_id,)),
        ModelRunRequest(
            "hierarchical.v1",
            "hierarchical_weighted_mean",
            (signal_id, reverse_signal_id),
            dimension_keys=("momentum", "reversal"),
        ),
    )
    for request in requests:
        result = runtime.run(inputs, signals, request)
        assert result.stats.fold_count == 0
        assert result.scores["score"].notna().any()
    with pytest.raises(ValueError, match="lacks_a_requested_feature"):
        runtime.run(
            inputs,
            signals,
            ModelRunRequest(
                "missing.v1",
                "hierarchical_weighted_mean",
                (signal_id, signal_id + ".absent"),
                dimension_keys=("price", "price"),
            ),
        )


def test_exact_feature_target_batch_is_shared_across_model_members(tmp_path: Path) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    runtime = ModelRuntime()
    ridge = runtime.run(
        inputs,
        signals,
        ModelRunRequest(
            "ridge.member.v1",
            "ridge_cross_sectional_regression",
            (signal_id,),
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ridge_alpha1_v1",
        ),
    )
    ols = runtime.run(
        inputs,
        signals,
        ModelRunRequest(
            "ols.member.v1",
            "ols_cross_sectional_regression",
            (signal_id,),
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ols_v1",
        ),
    )

    assert ridge.stats.shared_batch_reused is False
    assert ols.stats.shared_batch_reused is True
    np.testing.assert_array_equal(ols.training_context.features, ridge.training_context.features)
    np.testing.assert_array_equal(
        ols.training_context.target_values, ridge.training_context.target_values
    )
    assert not np.shares_memory(ols.training_context.features, ridge.training_context.features)
    assert not np.shares_memory(
        ols.training_context.target_values, ridge.training_context.target_values
    )
    assert ols.training_context.training_context_id != ridge.training_context.training_context_id


def test_bounded_parallel_folds_are_exactly_equal_to_serial_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    request = ModelRunRequest(
        "ridge.parallel-equivalence.v1",
        "ridge_cross_sectional_regression",
        (signal_id,),
        target_key="forward_rank_h5",
        training_preset_key="expanding_daily_ridge_alpha1_v1",
    )

    monkeypatch.setattr(model_runtime, "_MODEL_FOLD_WORKERS", 1)
    serial = ModelRuntime().run(inputs, signals, request)
    monkeypatch.setattr(model_runtime, "_MODEL_FOLD_WORKERS", 2)
    parallel = ModelRuntime().run(inputs, signals, request)

    assert parallel.training_context.training_context_fingerprint == (
        serial.training_context.training_context_fingerprint
    )
    assert parallel.folds == serial.folds
    assert parallel.fitted_states == serial.fitted_states
    assert parallel.score_dataset_id == serial.score_dataset_id
    assert parallel.score_fingerprint == serial.score_fingerprint
    pd.testing.assert_frame_equal(parallel.scores, serial.scores)


def test_model_runtime_evicts_all_arrays_owned_by_one_run_context(tmp_path: Path) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    request = ModelRunRequest(
        "ridge.eviction.v1",
        "ridge_cross_sectional_regression",
        (signal_id,),
        target_key="forward_rank_h5",
        training_preset_key="expanding_daily_ridge_alpha1_v1",
    )
    runtime = ModelRuntime()

    first = runtime.run(inputs, signals, request)
    assert runtime.run(inputs, signals, request).reused is True
    assert runtime.evict_run_context(inputs.context.run_context_id) is True

    rebuilt = runtime.run(inputs, signals, request)
    assert rebuilt.reused is False
    assert rebuilt.stats.shared_batch_reused is False
    assert rebuilt.training_context.training_context_fingerprint == (
        first.training_context.training_context_fingerprint
    )
    assert rebuilt.score_fingerprint == first.score_fingerprint
    assert runtime.evict_run_context("absent-run-context") is False


def test_model_assembly_verifies_one_signal_cache_only_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    original = signal_materialization._verified_manifest
    calls = 0

    def counted(*args: object, **kwargs: object) -> dict[str, object] | None:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(signal_materialization, "_verified_manifest", counted)
    ModelRuntime().run(
        inputs,
        signals,
        ModelRunRequest("identity.verify-once.v1", "single_signal_identity", (signal_id,)),
    )

    assert calls == 1


def test_target_cohort_is_frozen_but_outcome_can_cross_membership_exit(
    tmp_path: Path,
) -> None:
    inputs = _inputs(member_exit_ordinal=103)
    inputs, signals, signal_id = _security_signals(tmp_path, inputs=inputs)
    result = ModelRuntime().run(
        inputs,
        signals,
        ModelRunRequest(
            "ridge.membership-exit.v1",
            "ridge_cross_sectional_regression",
            (signal_id,),
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ridge_alpha1_v1",
        ),
    )
    context = result.training_context
    assert context.target_values is not None
    assert context.target_missing_reasons is not None
    exiting_item = next(
        item for item in inputs.context.security_asset_states if item.effective_to is not None
    )
    exiting = str(exiting_item.security_sid)
    assert exiting_item.effective_to is not None
    membership_exit_ordinal = context.sessions.index(exiting_item.effective_to)
    observation_ordinal = membership_exit_ordinal - 3
    exiting_observation = (context.row_session_ordinals == observation_ordinal) & (
        context.row_security_sids.astype(str) == exiting
    )
    assert exiting_observation.sum() == 1
    assert np.isfinite(context.target_values[exiting_observation]).all()
    assert pd.isna(context.target_missing_reasons[exiting_observation]).all()
    assert not (
        (context.row_session_ordinals == membership_exit_ordinal)
        & (context.row_security_sids.astype(str) == exiting)
    ).any()

    exit_session = context.sessions[observation_ordinal + 6]
    selection = inputs.frame("valuation_market")
    execution = inputs.execution_market()
    assert selection.loc[
        selection["security_sid"].astype(str).eq(exiting)
        & pd.to_datetime(selection["session_date"]).dt.date.eq(exit_session)
    ].empty
    assert not execution.loc[
        execution["security_sid"].astype(str).eq(exiting)
        & pd.to_datetime(execution["session_date"]).dt.date.eq(exit_session)
    ].empty

    finite = np.isfinite(context.target_values)
    assert (finite ^ pd.notna(context.target_missing_reasons)).all()


def test_missing_post_exit_price_uses_complete_lifecycle_outcome_only(
    tmp_path: Path,
) -> None:
    inputs = _inputs(member_exit_ordinal=103, cash_lifecycle=True)
    inputs, signals, signal_id = _security_signals(tmp_path, inputs=inputs)
    result = ModelRuntime().run(
        inputs,
        signals,
        ModelRunRequest(
            "ridge.lifecycle-outcome.v1",
            "ridge_cross_sectional_regression",
            (signal_id,),
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ridge_alpha1_v1",
        ),
    )
    context = result.training_context
    assert context.target_values is not None
    assert context.target_missing_reasons is not None
    assert context.target_maturity_ordinals is not None
    event = inputs.context.lifecycle_events[0]
    membership_exit_ordinal = context.sessions.index(event.effective_session)
    observation_ordinal = membership_exit_ordinal - 3
    selected = (context.row_session_ordinals == observation_ordinal) & (
        context.row_security_sids.astype(str) == str(event.security_sid)
    )

    assert selected.sum() == 1
    assert np.isfinite(context.target_values[selected]).all()
    assert pd.isna(context.target_missing_reasons[selected]).all()
    assert (
        context.target_maturity_ordinals[selected].item()
        > context.target_exit_ordinals[selected].item()
    )
    exact_exit = context.sessions[context.target_exit_ordinals[selected].item()]
    execution = inputs.execution_market()
    assert execution.loc[
        execution["security_sid"].astype(str).eq(str(event.security_sid))
        & pd.to_datetime(execution["session_date"]).dt.date.eq(exact_exit)
    ].empty


def test_incomplete_post_exit_outcome_is_excluded_without_horizon_shift(
    tmp_path: Path,
) -> None:
    inputs = _inputs(member_exit_ordinal=103, drop_post_exit=True)
    inputs, signals, signal_id = _security_signals(tmp_path, inputs=inputs)
    context = (
        ModelRuntime()
        .run(
            inputs,
            signals,
            ModelRunRequest(
                "ridge.incomplete-outcome.v1",
                "ridge_cross_sectional_regression",
                (signal_id,),
                target_key="forward_rank_h5",
                training_preset_key="expanding_daily_ridge_alpha1_v1",
            ),
        )
        .training_context
    )
    exiting_item = next(
        item for item in inputs.context.security_asset_states if item.effective_to is not None
    )
    assert exiting_item.effective_to is not None
    membership_exit_ordinal = context.sessions.index(exiting_item.effective_to)
    observation_ordinal = membership_exit_ordinal - 3
    selected = (context.row_session_ordinals == observation_ordinal) & (
        context.row_security_sids.astype(str) == str(exiting_item.security_sid)
    )

    assert np.isnan(context.target_values[selected]).all()
    assert context.target_missing_reasons[selected].item() == "target_outcome_incomplete"
    assert context.target_exit_ordinals[selected].item() == observation_ordinal + 6


def test_standardized_ridge_centered_solve_matches_explicit_design() -> None:
    generator = np.random.default_rng(24)
    features = generator.normal(size=(4096, 4)).astype(np.float64)
    features[:, 3] = 7.0
    target = generator.normal(size=4096).astype(np.float64)
    schema = FeatureSchema(("a", "b", "c", "constant"), version_number=2)
    adapter = StandardizedRidgeRegressionAdapter()
    state = adapter.fit_dense(
        features,
        target,
        feature_schema=schema,
        seed=24,
        hyperparameters={"alpha": 1},
    )

    means = features.mean(axis=0)
    scales = features.std(axis=0)
    scales[scales == 0.0] = 1.0
    standardized = (features - means) / scales
    standardized[:, features.std(axis=0) == 0.0] = 0.0
    design = np.column_stack((np.ones(len(features)), standardized))
    penalty = np.eye(design.shape[1])
    penalty[0, 0] = 0.0
    reference = np.linalg.solve(design.T @ design + penalty, design.T @ target)
    expected = design @ reference
    actual = adapter.predict_array(state, features)

    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def test_mixed_cash_and_successor_lifecycle_target_matches_settlement_value() -> None:
    source_sid = uuid.uuid4()
    successor_sid = uuid.uuid4()
    last_trade = date(2024, 1, 2)
    settlement = date(2024, 1, 3)
    exit_day = date(2024, 1, 5)
    event = RunLifecycleEvent(
        lifecycle_event_id=uuid.uuid4(),
        lifecycle_revision_id=uuid.uuid4(),
        security_sid=source_sid,
        event_type="stock_and_cash_merger",
        known_at=datetime(2024, 1, 4, 20, tzinfo=UTC),
        effective_session=settlement,
        last_trading_session=last_trade,
        settlement_session=settlement,
        settlement_document={
            "settlement_leg_count": 2,
            "settlement_legs": [
                {
                    "leg_kind": "cash",
                    "currency": "USD",
                    "valuation_policy": "fixed_cash",
                    "target_security_id": None,
                    "quantity_per_source_share": None,
                    "cash_amount_per_source_share": "50",
                },
                {
                    "leg_kind": "successor_security",
                    "currency": None,
                    "valuation_policy": "successor_market_value",
                    "target_security_id": str(successor_sid),
                    "quantity_per_source_share": "0.5",
                    "cash_amount_per_source_share": None,
                },
            ],
        },
        evidence_fingerprint="a" * 64,
    )
    market = pd.DataFrame(
        {
            "session_date": [last_trade, settlement, exit_day],
            "security_sid": [str(source_sid), str(successor_sid), str(successor_sid)],
            "open_adj": [108.0, 118.0, 132.0],
            "close_adj": [110.0, 120.0, 133.0],
            "close_as_traded": [100.0, 120.0, 133.0],
        }
    )
    market["session_date"] = pd.to_datetime(market["session_date"])
    indexed = market.set_index(["session_date", "security_sid"])

    resolved = _complete_lifecycle_target_return(
        event,
        market=indexed,
        entry_day=date(2024, 1, 1),
        exit_day=exit_day,
        entry_open=100.0,
    )

    assert resolved is not None
    value, known_at = resolved
    expected = 110.0 / 100.0 * (50.0 / 100.0 + 0.5 * 120.0 / 100.0 * 132.0 / 120.0) - 1.0
    assert value == pytest.approx(expected)
    assert known_at == event.known_at


def test_h5_target_and_fold_maturity_follow_next_open_semantics(tmp_path: Path) -> None:
    inputs, signals, signal_id = _security_signals(tmp_path)
    result = ModelRuntime().run(
        inputs,
        signals,
        ModelRunRequest(
            "ridge.target-proof.v1",
            "ridge_cross_sectional_regression",
            (signal_id,),
            target_key="forward_rank_h5",
            training_preset_key="expanding_daily_ridge_alpha1_v1",
        ),
    )
    context = result.training_context
    assert context.target_values is not None
    assert context.target_exit_ordinals is not None
    observation_ordinal = 20
    entry = context.sessions[observation_ordinal + 1]
    exit_session = context.sessions[observation_ordinal + 6]
    market = inputs.frame("valuation_market").copy()
    market["session_date"] = pd.to_datetime(market["session_date"]).dt.date
    entry_open = market.loc[market["session_date"] == entry].set_index("security_sid")["open_adj"]
    exit_open = market.loc[market["session_date"] == exit_session].set_index("security_sid")[
        "open_adj"
    ]
    expected = (exit_open / entry_open - 1.0).rank(method="average")
    expected = 2.0 * (expected - 1.0) / (len(expected) - 1.0) - 1.0
    selected = context.row_session_ordinals == observation_ordinal
    actual = pd.Series(
        context.target_values[selected],
        index=context.row_security_sids[selected].astype(str),
    )
    pd.testing.assert_series_equal(actual.sort_index(), expected.sort_index(), check_names=False)
    assert set(context.target_exit_ordinals[selected]) == {observation_ordinal + 6}

    ordinal_by_session = {day: index for index, day in enumerate(context.sessions)}
    for fold in result.folds:
        train_ordinals = {ordinal_by_session[day] for day in fold.train_sessions}
        train_rows = np.isin(context.row_session_ordinals, tuple(train_ordinals))
        assert (
            context.target_exit_ordinals[train_rows].max()
            <= ordinal_by_session[fold.validation_sessions[0]]
        )


def _security_signals(
    tmp_path: Path,
    *,
    inputs: ResolvedRunInputs | None = None,
) -> tuple[ResolvedRunInputs, SignalMaterializationResult, str]:
    inputs = inputs or _inputs()
    factors = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        inputs,
        FactorMaterializationRequest(definition_ids=("core.total_return.w5",)),
    )
    view = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="core.total_return.w5",
            asset_type="stock",
            asset_context_fingerprint=inputs.context.asset_pool_release_fingerprint,
            transforms=(CrossSectionalRankStep(),),
        )
    )
    reverse_view = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="core.total_return.w5",
            asset_type="stock",
            asset_context_fingerprint=inputs.context.asset_pool_release_fingerprint,
            transforms=(CrossSectionalRankStep(direction=-1),),
        )
    )
    signals = SignalMaterializationService(cache_root=tmp_path / "signals").materialize(
        factors, signal_views=(view, reverse_view)
    )
    return inputs, signals, view.signal_view_id


def _inputs(
    *,
    member_exit_ordinal: int | None = None,
    cash_lifecycle: bool = False,
    drop_post_exit: bool = False,
) -> ResolvedRunInputs:
    sessions = pd.bdate_range("2024-01-02", periods=230)
    member_exit = sessions[member_exit_ordinal].date() if member_exit_ordinal is not None else None
    pool = _pool(
        sessions[0].date(),
        sessions[-1].date(),
        member_exit=member_exit,
        cash_lifecycle=cash_lifecycle,
    )
    window = ResolvedRunWindow(
        requested_start=sessions[180].date(),
        requested_end=sessions[-1].date(),
        input_history_start=sessions[0].date(),
        first_factor_ready_session=sessions[6].date(),
        first_model_prediction_session=sessions[180].date(),
        first_decision_session=sessions[181].date(),
        first_execution_session=sessions[182].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    context = RunContextService(
        _Boundary(pool), project_root=ROOT, data_root=ROOT / "data"
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel="research_model_fixture",
            window=window,
            factor_dataset_ids=(),
        )
    )
    ordinal = np.arange(len(sessions), dtype=np.float64)
    source_as_of = datetime(2026, 9, 3, tzinfo=UTC)
    valuation: list[pd.DataFrame] = []
    for security_offset, security_sid in enumerate(context.available_security_sids):
        trend = 60.0 + security_offset * 4.0 + ordinal * (0.015 + security_offset * 0.001)
        cycle = np.sin(ordinal / (8.0 + security_offset)) * (1.0 + security_offset / 20)
        close = trend + cycle
        valuation.append(
            pd.DataFrame(
                {
                    "security_sid": str(security_sid),
                    "session_date": sessions,
                    "open_adj": close * (0.998 + security_offset * 0.0001),
                    "close_adj": close,
                    "close_as_traded": close,
                    "adjustment_factor": 1.0,
                    "volume_provider_split_normalized": 1_000_000.0 + ordinal * 20,
                    "source_as_of_at": source_as_of,
                }
            )
        )
    market = pd.concat(valuation, ignore_index=True)
    if cash_lifecycle or drop_post_exit:
        source_sid = (
            pool.lifecycle_events[0].security_sid
            if cash_lifecycle
            else next(
                item.security_sid for item in pool.asset_states if item.effective_to is not None
            )
        )
        if member_exit is None:
            raise AssertionError("post-exit gap fixture requires a membership exit")
        market = market.loc[
            ~(
                market["security_sid"].astype(str).eq(str(source_sid))
                & (pd.to_datetime(market["session_date"]).dt.date >= member_exit)
            )
        ].copy()
    benchmark = market.loc[market["security_sid"] == str(context.available_security_sids[0])].copy()
    selection = market
    if member_exit is not None:
        exiting = next(
            str(item.security_sid)
            for item in context.security_asset_states
            if item.effective_to is not None
        )
        selection = market.loc[
            ~(
                market["security_sid"].astype(str).eq(exiting)
                & (pd.to_datetime(market["session_date"]).dt.date >= member_exit)
            )
        ].copy()
    return ResolvedRunInputs(
        context=context,
        frames={
            "benchmark_market": benchmark,
            "calendar": pd.DataFrame(
                {
                    "calendar_key": "XNYS",
                    "session_date": sessions,
                    "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC")
                    + pd.Timedelta(hours=21),
                }
            ),
            "valuation_market": selection,
        },
        execution_market=market,
    )


def _pool(
    coverage_start: date,
    coverage_end: date,
    *,
    member_exit: date | None = None,
    cash_lifecycle: bool = False,
) -> ResolvedAssetPool:
    securities = tuple(
        uuid.uuid5(uuid.NAMESPACE_URL, f"model-runtime-security:{index}") for index in range(8)
    )
    bindings = tuple(
        AssetPoolDatasetBinding(
            dataset_role=role,
            data_category=(
                "trading_calendar_session" if role == "calendar" else "daily_ohlcv_market_bar"
            ),
            dataset_key="calendar_session" if role == "calendar" else "market_daily_bar",
            dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"model-dataset:{role}"),
            revision_fingerprint=sha256_hexdigest({"model_role": role}),
            quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"model-quality:{role}"),
            coverage_start=coverage_start,
            coverage_end=coverage_end,
        )
        for role in ("benchmark_market", "calendar", "valuation_market")
    )
    asset_states = tuple(
        AssetPoolAssetState(
            security_sid=security_sid,
            listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"model-listing:{security_sid}"),
            security_key=f"model-security-{index}",
            name=f"Model Security {index}",
            market_key="US",
            instrument_family="stock",
            venue_mic="XNYS",
            currency="USD",
            calendar_key="XNYS",
            effective_from=coverage_start,
            effective_to=member_exit if index == 0 else None,
            observed_at=None,
            data_admitted=True,
            reason_codes=(),
        )
        for index, security_sid in enumerate(securities)
    )
    lifecycle_events: tuple[AssetPoolLifecycleEvent, ...] = ()
    if cash_lifecycle:
        if member_exit is None:
            raise AssertionError("cash lifecycle fixture requires a membership exit")
        last_trading = pd.bdate_range(end=member_exit, periods=2)[0].date()
        lifecycle_events = (
            AssetPoolLifecycleEvent(
                lifecycle_event_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-cash-event"),
                lifecycle_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-lifecycle-revision"),
                security_sid=securities[0],
                event_type="cash_merger",
                known_at=(
                    datetime.combine(member_exit, datetime.min.time(), tzinfo=UTC)
                    + timedelta(days=10, hours=23)
                ),
                effective_session=member_exit,
                last_trading_session=last_trading,
                settlement_session=member_exit,
                settlement_document={
                    "settlement_leg_count": 1,
                    "settlement_legs": [
                        {
                            "leg_kind": "cash",
                            "currency": "USD",
                            "valuation_policy": "fixed_cash",
                            "target_security_id": None,
                            "quantity_per_source_share": None,
                            "cash_amount_per_source_share": "60",
                        }
                    ],
                },
                evidence_fingerprint=sha256_hexdigest({"event": "cash-merger"}),
            ),
        )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-asset-pool"),
        profile="research_backtest",
        activation_channel="research_model_fixture",
        head_generation=1,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-universe"),
        universe_key="sp500_historical_free_research",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-membership"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-bindings"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-gate"),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        release_fingerprint=sha256_hexdigest({"asset_pool": "model"}),
        bindings=bindings,
        asset_states=asset_states,
        lifecycle_events=lifecycle_events,
    )
