from __future__ import annotations

import uuid
from dataclasses import fields
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolDatasetBinding,
    AssetPoolEligibility,
    ResolvedAssetPool,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.model.runtime import ModelRunRequest, ModelRuntime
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
    assert ols.training_context.features is ridge.training_context.features
    assert ols.training_context.target_values is ridge.training_context.target_values
    assert ols.training_context.training_context_id != ridge.training_context.training_context_id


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
) -> tuple[ResolvedRunInputs, SignalMaterializationResult, str]:
    inputs = _inputs()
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


def _inputs() -> ResolvedRunInputs:
    sessions = pd.bdate_range("2024-01-02", periods=230)
    pool = _pool(sessions[0].date(), sessions[-1].date())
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
    for security_offset, security_sid in enumerate(context.eligible_security_sids):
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
                    "adjustment_factor": 1.0,
                    "volume_provider_split_normalized": 1_000_000.0 + ordinal * 20,
                    "source_as_of_at": source_as_of,
                }
            )
        )
    market = pd.concat(valuation, ignore_index=True)
    benchmark = market.loc[market["security_sid"] == str(context.eligible_security_sids[0])].copy()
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
            "valuation_market": market,
        },
    )


def _pool(coverage_start: date, coverage_end: date) -> ResolvedAssetPool:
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
    eligibility = tuple(
        AssetPoolEligibility(
            security_sid=security_sid,
            listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"model-listing:{security_sid}"),
            security_key=f"model-security-{index}",
            name=f"Model Security {index}",
            asset_class="equity",
            instrument_type="common_stock",
            venue_mic="XNYS",
            currency="USD",
            calendar_key="XNYS",
            effective_from=coverage_start,
            effective_to=None,
            observed_at=None,
            eligible=True,
            reason_codes=(),
        )
        for index, security_sid in enumerate(securities)
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-asset-pool"),
        profile="research_backtest",
        activation_channel="research_model_fixture",
        head_generation=1,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-universe"),
        universe_key="model_fixture",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-membership"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-bindings"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "model-gate"),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        release_fingerprint=sha256_hexdigest({"asset_pool": "model"}),
        bindings=bindings,
        eligibility=eligibility,
    )
