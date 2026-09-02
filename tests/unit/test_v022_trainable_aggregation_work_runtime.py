from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from inspect import getsource
from pathlib import Path

import pandas as pd
import pytest

import style_rotation.runtime.trainable_aggregation_work_runtime as work_runtime
from style_rotation.runtime.aggregation_work_runtime import (
    AggregationCalculation,
    AggregationOutputPoint,
    SignalManifestPoint,
    _factor_materialization_matches_feature_roles,
)
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.trainable_aggregation import (
    AdjustedOpenPoint,
    FixedSessionTarget,
    TrainableAggregationError,
)
from style_rotation.runtime.trainable_aggregation_publication import (
    StagedTrainableFoldCheckpoint,
    _restore_trainable_fold_checkpoint,
)
from style_rotation.runtime.trainable_aggregation_work_runtime import (
    TrainableAggregationExecutionRequest,
    TrainableFeatureInput,
    _execute_with_staged_fold_checkpoints,
    _v023_factor_feature_inputs,
    execute_trainable_aggregation,
)


def test_supervised_factor_materialization_allows_non_model_defense_dependencies() -> None:
    model_inputs = ("xs.XS003_MOM_12_7",)
    selection = {
        "ordered_definition_ids": [*model_inputs, "context.RSP_SPY_REL_LOGRET_63"],
        "materialized_definition_ids": [
            *model_inputs,
            "context.RSP_SPY_REL_LOGRET_63",
        ],
        "defense_dependency_definition_ids": ["context.RSP_SPY_REL_LOGRET_63"],
        "model_feature_schema": {"ordered_definition_ids": list(model_inputs)},
    }

    assert _factor_materialization_matches_feature_roles(2, model_inputs, selection)
    assert not _factor_materialization_matches_feature_roles(1, model_inputs, selection)
    assert not _factor_materialization_matches_feature_roles(
        2, ("xs.WRONG",), selection
    )
    assert not _factor_materialization_matches_feature_roles(2, (), selection)


def test_adjusted_open_target_resolves_only_the_bound_overlay_history() -> None:
    source = getsource(work_runtime._adjusted_opens)

    assert "load_adjusted_open_rows" in source
    assert "FROM data.daily_bar" not in source
    assert "v023_dataset_overlay_binding" not in source


def test_trainable_publication_completes_feature_incomplete_cohort_rows() -> None:
    decision_date = date(2024, 1, 5)
    cutoff = datetime(2024, 1, 5, 21, tzinfo=UTC)
    predicted_id = uuid.uuid4()
    missing_id = uuid.uuid4()
    source = AggregationCalculation(
        family_key="ridge_cross_sectional_regression",
        parameter_preset_key=None,
        points=(
            AggregationOutputPoint(
                asset_id=predicted_id,
                asset_key="predicted",
                decision_date=decision_date,
                signal_value=Decimal("0.5"),
                known_at=cutoff,
                input_revision="a" * 64,
                missing_reason=None,
            ),
        ),
        calculation_fingerprint="b" * 64,
    )

    completed = work_runtime._complete_trainable_publication_panel(
        source,
        security_keys_by_asset_id={
            predicted_id: "predicted",
            missing_id: "feature_incomplete",
        },
        decision_cutoff_at_by_date={decision_date: cutoff},
        publication_security_ids_by_date={
            decision_date: frozenset((predicted_id, missing_id))
        },
        prediction_start=decision_date,
        prediction_end=decision_date,
    )

    assert len(completed.points) == 2
    missing = next(point for point in completed.points if point.asset_id == missing_id)
    assert missing.signal_value is None
    assert missing.missing_reason == "trainable_feature_incomplete"
    assert missing.known_at == cutoff
    assert completed.calculation_fingerprint != source.calculation_fingerprint


def test_v023_factor_panel_projects_security_identity_and_preserves_order() -> None:
    sessions = (date(2024, 1, 2), date(2024, 1, 3))
    securities = (uuid.uuid4(), uuid.uuid4())
    legacy_assets = (uuid.uuid4(), uuid.uuid4())
    cutoffs = {
        day: datetime.combine(day, time(21), tzinfo=UTC) for day in sessions
    }
    index = pd.MultiIndex.from_tuples(
        (
            (pd.Timestamp(day), str(legacy_asset))
            for day in sessions
            for legacy_asset in reversed(legacy_assets)
        ),
        names=("session_date", "asset_id"),
    )
    panel = pd.DataFrame(
        {
            "factor.a": (1.0, 2.0, 3.0, 4.0),
            "factor.b": (5.0, float("nan"), 7.0, 8.0),
        },
        index=index,
        dtype="float64",
    )

    inputs = _v023_factor_feature_inputs(
        factor_panel=panel,
        ordered_definition_ids=("factor.a", "factor.b"),
        cache_key="a" * 64,
        effective_start=sessions[0],
        security_keys={securities[0]: "s0", securities[1]: "s1"},
        legacy_asset_id_by_security_id={
            securities[0]: legacy_assets[0],
            securities[1]: legacy_assets[1],
        },
        cohort_sessions=sessions,
        decision_cutoff_at_by_date=cutoffs,
    )

    assert tuple(item.feature_key for item in inputs) == ("factor.a", "factor.b")
    assert tuple(
        (point.decision_date, point.asset_id)
        for point in inputs[0].points
        if point is not None
    ) == tuple(
        (day, security_id)
        for day in sessions
        for security_id in sorted(securities, key=str)
    )
    missing = [
        point
        for point in inputs[1].points
        if point is not None and point.signal_value is None
    ]
    assert len(missing) == 1
    assert missing[0].missing_reason == "v023_factor_missing"


def test_v023_factor_panel_preserves_sparse_warmup_boundary() -> None:
    sessions = (date(2024, 1, 2), date(2024, 1, 3))
    security_id = uuid.uuid4()
    legacy_asset_id = uuid.uuid4()
    panel = pd.DataFrame(
        {"factor.a": (1.0,)},
        index=pd.MultiIndex.from_tuples(
            ((pd.Timestamp(sessions[1]), str(legacy_asset_id)),),
            names=("session_date", "asset_id"),
        ),
    )

    inputs = _v023_factor_feature_inputs(
        factor_panel=panel,
        ordered_definition_ids=("factor.a",),
        cache_key="a" * 64,
        effective_start=sessions[1],
        security_keys={security_id: "s0"},
        legacy_asset_id_by_security_id={security_id: legacy_asset_id},
        cohort_sessions=sessions,
        decision_cutoff_at_by_date={
            day: datetime.combine(day, time(21), tzinfo=UTC) for day in sessions
        },
    )

    assert len(inputs[0].points) == 1
    assert inputs[0].points[0] is not None
    assert inputs[0].points[0].decision_date == sessions[1]
    assert inputs[0].points[0].signal_value == Decimal("1.0")


def test_v023_sparse_listing_history_executes_against_exact_candidate_mask() -> None:
    source = _request("ols_cross_sectional_regression")
    securities = tuple(source.security_keys_by_asset_id)
    legacy_assets = {security_id: uuid.uuid4() for security_id in securities}
    candidates = {
        day: frozenset(securities[:2] if ordinal < 5 else securities)
        for ordinal, day in enumerate(source.sessions)
    }
    records = [
        {
            "session_date": pd.Timestamp(day),
            "asset_id": str(legacy_assets[security_id]),
            "factor.a": float(10 + ordinal + security_id.int),
            "factor.b": float(20 + ordinal + security_id.int),
        }
        for ordinal, day in enumerate(source.sessions[:-7])
        for security_id in candidates[day]
    ]
    panel = pd.DataFrame.from_records(records).set_index(["session_date", "asset_id"])
    inputs = _v023_factor_feature_inputs(
        factor_panel=panel,
        ordered_definition_ids=("factor.a", "factor.b"),
        cache_key="b" * 64,
        effective_start=source.sessions[0],
        security_keys=source.security_keys_by_asset_id,
        legacy_asset_id_by_security_id=legacy_assets,
        cohort_sessions=source.sessions[:-7],
        decision_cutoff_at_by_date={
            day: source.decision_cutoff_at_by_date[day] for day in source.sessions[:-7]
        },
    )
    request = TrainableAggregationExecutionRequest(
        **{
            field: getattr(source, field)
            for field in source.__dataclass_fields__
            if field not in {
                "feature_inputs",
                "candidate_security_ids_by_date",
                "candidate_mask_is_feature_complete",
            }
        },
        feature_inputs=inputs,
        candidate_security_ids_by_date=candidates,
        candidate_mask_is_feature_complete=False,
    )

    execution = execute_trainable_aggregation(request)

    assert execution.calculation.points
    assert all(
        point.asset_id in candidates[point.decision_date]
        for point in execution.calculation.points
    )


def test_v023_factor_panel_rejects_duplicate_projected_identity() -> None:
    session = date(2024, 1, 2)
    security_id = uuid.uuid4()
    legacy_asset_id = uuid.uuid4()
    panel = pd.DataFrame(
        {
            "session_date": (pd.Timestamp(session), pd.Timestamp(session)),
            "asset_id": (str(legacy_asset_id), str(legacy_asset_id)),
            "factor.a": (1.0, 2.0),
        }
    ).set_index(["session_date", "asset_id"])

    with pytest.raises(TrainableAggregationError, match="duplicate"):
        _v023_factor_feature_inputs(
            factor_panel=panel,
            ordered_definition_ids=("factor.a",),
            cache_key="c" * 64,
            effective_start=session,
            security_keys={security_id: "s0"},
            legacy_asset_id_by_security_id={security_id: legacy_asset_id},
            cohort_sessions=(session,),
            decision_cutoff_at_by_date={
                session: datetime.combine(session, time(21), tzinfo=UTC)
            },
        )


def test_v023_execution_request_accepts_185_ordered_features() -> None:
    source = _request("ols_cross_sectional_regression")
    inputs = tuple(
        TrainableFeatureInput(f"factor.{ordinal}", "a" * 64, ())
        for ordinal in range(185)
    )

    request = TrainableAggregationExecutionRequest(
        **{
            field: getattr(source, field)
            for field in source.__dataclass_fields__
            if field not in {"feature_inputs", "feature_schema_version_number"}
        },
        feature_inputs=inputs,
        feature_schema_version_number=2,
    )

    assert len(request.feature_inputs) == 185
    with pytest.raises(ValueError, match="at most 32"):
        TrainableAggregationExecutionRequest(
            **{
                field: getattr(source, field)
                for field in source.__dataclass_fields__
                if field not in {"feature_inputs", "feature_schema_version_number"}
            },
            feature_inputs=inputs[:33],
            feature_schema_version_number=1,
        )


def test_ols_work_runtime_consumes_all_inputs_and_emits_exact_oof_panel() -> None:
    request = _request("ols_cross_sectional_regression")

    execution = execute_trainable_aggregation(request)

    assert execution.feature_schema.ordered_feature_keys == ("momentum", "quality")
    assert execution.oof_result.adapter_key == "ols_cross_sectional_regression"
    assert {point.decision_date for point in execution.calculation.points} == set(
        request.sessions[15:18]
    )
    assert len(execution.calculation.points) == 9
    assert all(point.missing_reason is None for point in execution.calculation.points)
    assert all(
        point.input_revision == execution.oof_result.fingerprint
        for point in execution.calculation.points
    )


def test_ridge_work_runtime_accepts_canonical_decimal_alpha() -> None:
    execution = execute_trainable_aggregation(_request("ridge_cross_sectional_regression"))

    assert execution.oof_result.adapter_key == "ridge_cross_sectional_regression"
    assert len(execution.oof_result.fitted_folds) == 2
    assert len(execution.calculation.calculation_fingerprint) == 64


def test_random_forest_work_runtime_emits_strict_oof_predictions() -> None:
    execution = execute_trainable_aggregation(_request("random_forest_cross_sectional_regression"))

    assert execution.oof_result.adapter_key == "random_forest_cross_sectional_regression"
    assert execution.oof_result.adapter_version == "sklearn_random_forest_regressor_v1"
    assert len(execution.oof_result.fitted_folds) == 2
    assert len(execution.calculation.points) == 9


def test_lightgbm_work_runtime_emits_strict_oof_predictions() -> None:
    execution = execute_trainable_aggregation(_request("lightgbm_cross_sectional_regression"))

    assert execution.oof_result.adapter_key == "lightgbm_cross_sectional_regression"
    assert execution.oof_result.adapter_version == "lightgbm_regressor_cpu_v1"
    assert len(execution.oof_result.fitted_folds) == 2
    assert len(execution.calculation.points) == 9


def test_xgboost_work_runtime_emits_strict_oof_predictions() -> None:
    execution = execute_trainable_aggregation(_request("xgboost_cross_sectional_regression"))

    assert execution.oof_result.adapter_key == "xgboost_cross_sectional_regression"
    assert execution.oof_result.adapter_version == "xgboost_regressor_cpu_hist_v1"
    assert len(execution.oof_result.fitted_folds) == 2
    assert len(execution.calculation.points) == 9


def test_production_request_releases_consumed_feature_rows() -> None:
    source = _request("ols_cross_sectional_regression")
    consumable_inputs = tuple(
        TrainableFeatureInput(
            item.feature_key,
            item.manifest_fingerprint,
            list(item.points),
        )
        for item in source.feature_inputs
    )
    request = TrainableAggregationExecutionRequest(
        **{
            field: getattr(source, field)
            for field in source.__dataclass_fields__
            if field not in {"feature_inputs", "consume_source_panels"}
        },
        feature_inputs=consumable_inputs,
        consume_source_panels=True,
    )

    execution = execute_trainable_aggregation(request)

    assert len(execution.calculation.points) == 9
    assert all(
        isinstance(item.points, list) and all(point is None for point in item.points)
        for item in consumable_inputs
    )


def test_ensemble_members_can_reuse_one_read_only_verified_source_panel() -> None:
    request = _request("ols_cross_sectional_regression")
    shared_inputs = request.feature_inputs
    shared_opens = request.adjusted_opens

    first = execute_trainable_aggregation(request)
    second = execute_trainable_aggregation(request)

    assert first.calculation.calculation_fingerprint == (second.calculation.calculation_fingerprint)
    assert request.feature_inputs is shared_inputs
    assert request.adjusted_opens is shared_opens
    assert all(point is not None for item in shared_inputs for point in item.points)


def test_production_execution_stages_two_verified_objects_per_completed_fold(
    tmp_path: Path,
) -> None:
    execution = _execute_with_staged_fold_checkpoints(
        _request("ols_cross_sectional_regression"),
        object_store=LocalPayloadObjectStore(tmp_path / "objects"),
    )

    staged = tuple((tmp_path / "objects" / "sha256").glob("*.parquet"))
    assert len(execution.folds) == 2
    assert len(staged) == len(execution.folds) * 2


def test_checkpoint_failure_retains_only_the_prior_complete_fold(tmp_path: Path) -> None:
    class FailAfterFirstFoldStore(LocalPayloadObjectStore):
        calls = 0

        def publish(self, content: bytes, *, file_extension: str) -> object:
            if self.calls == 2:
                raise RuntimeError("injected checkpoint write failure")
            self.calls += 1
            return super().publish(content, file_extension=file_extension)

    store = FailAfterFirstFoldStore(tmp_path / "objects")

    with pytest.raises(RuntimeError, match="injected checkpoint write failure"):
        _execute_with_staged_fold_checkpoints(
            _request("ols_cross_sectional_regression"),
            object_store=store,
        )

    staged = tuple((tmp_path / "objects" / "sha256").glob("*.parquet"))
    assert len(staged) == 2


def test_durable_checkpoint_resume_reuses_only_the_complete_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request("ols_cross_sectional_regression")
    baseline = execute_trainable_aggregation(request)
    store = LocalPayloadObjectStore(tmp_path / "objects")
    durable: list[StagedTrainableFoldCheckpoint] = []
    persisted_on_resume: list[int] = []
    fail_second = True

    def persist(_engine: object, **arguments: object) -> None:
        nonlocal fail_second
        checkpoint = arguments["checkpoint"]
        assert isinstance(checkpoint, StagedTrainableFoldCheckpoint)
        if fail_second and checkpoint.fold_ordinal == 1:
            raise RuntimeError("injected durable checkpoint interruption")
        durable.append(checkpoint)
        if not fail_second:
            persisted_on_resume.append(checkpoint.fold_ordinal)

    def load(_engine: object, **arguments: object) -> tuple[object, ...]:
        folds = arguments["folds"]
        return tuple(
            _restore_trainable_fold_checkpoint(
                store,
                staged=checkpoint,
                matrix_fingerprint=str(arguments["matrix_fingerprint"]),
                adapter_key=str(arguments["adapter_key"]),
                adapter_version=str(arguments["adapter_version"]),
                fold=folds[checkpoint.fold_ordinal],
            )
            for checkpoint in durable
        )

    monkeypatch.setattr(work_runtime, "persist_trainable_fold_checkpoint", persist)
    monkeypatch.setattr(work_runtime, "load_trainable_fold_checkpoint_prefix", load)
    durable_arguments = {
        "engine": object(),
        "object_store": store,
        "graph_work_item_id": uuid.uuid4(),
        "member_ordinal": 0,
        "worker_key": "worker-a",
        "fencing_token": 7,
    }
    with pytest.raises(RuntimeError, match="injected durable checkpoint interruption"):
        _execute_with_staged_fold_checkpoints(request, **durable_arguments)
    assert [checkpoint.fold_ordinal for checkpoint in durable] == [0]

    fail_second = False
    resumed = _execute_with_staged_fold_checkpoints(request, **durable_arguments)

    assert persisted_on_resume == [1]
    assert resumed.restored_fold_count == 1
    assert resumed.oof_result == baseline.oof_result
    assert resumed.calculation == baseline.calculation


def test_work_runtime_uses_the_complete_feature_cross_section() -> None:
    request = _request("ols_cross_sectional_regression")
    first = request.feature_inputs[0]
    changed = list(first.points)
    missing_index = next(
        index
        for index, point in enumerate(changed)
        if point.decision_date == request.prediction_start
    )
    changed[missing_index] = SignalManifestPoint(
        asset_id=changed[missing_index].asset_id,
        asset_key=changed[missing_index].asset_key,
        decision_date=changed[missing_index].decision_date,
        signal_value=None,
        known_at=changed[missing_index].known_at,
        input_revision=changed[missing_index].input_revision,
        missing_reason="provider_gap",
    )
    bad = TrainableAggregationExecutionRequest(
        **{
            field: getattr(request, field)
            for field in request.__dataclass_fields__
            if field != "feature_inputs"
        },
        feature_inputs=(
            TrainableFeatureInput(first.feature_key, first.manifest_fingerprint, tuple(changed)),
            request.feature_inputs[1],
        ),
    )

    execution = execute_trainable_aggregation(bad)

    first_date_points = [
        point
        for point in execution.calculation.points
        if point.decision_date == request.prediction_start
    ]
    assert len(first_date_points) == 2
    assert changed[missing_index].asset_id not in {point.asset_id for point in first_date_points}


def _request(family_key: str) -> TrainableAggregationExecutionRequest:
    start = date(2020, 1, 2)
    sessions = tuple(start + timedelta(days=index) for index in range(25))
    securities = tuple(uuid.UUID(int=index) for index in (1, 2, 3))
    mapping = {
        security_id: f"s{ordinal}" for ordinal, security_id in enumerate(securities, start=1)
    }
    cutoffs = {day: datetime.combine(day, time(21), tzinfo=UTC) for day in sessions}
    candidates = {day: frozenset(securities) for day in sessions}
    inputs = []
    for feature_ordinal, feature_key in enumerate(("momentum", "quality"), start=1):
        points = tuple(
            SignalManifestPoint(
                asset_id=asset_id,
                asset_key=f"s{security_ordinal}",
                decision_date=day,
                signal_value=Decimal(feature_ordinal * 10 + security_ordinal + day_ordinal),
                known_at=cutoffs[day],
                input_revision=f"revision-{feature_key}",
                missing_reason=None,
            )
            for day_ordinal, day in enumerate(sessions)
            for security_ordinal, asset_id in enumerate(securities, start=1)
        )
        inputs.append(TrainableFeatureInput(feature_key, "a" * 64, points))
    opens = tuple(
        AdjustedOpenPoint(
            security_id=security_id,
            security_key=f"s{security_ordinal}",
            session_date=day,
            adjusted_open=Decimal(100 + security_ordinal * 5 + day_ordinal),
            known_at=datetime.combine(day, time(14), tzinfo=UTC),
        )
        for day_ordinal, day in enumerate(sessions)
        for security_ordinal, security_id in enumerate(securities, start=1)
    )
    if family_key == "ols_cross_sectional_regression":
        adapter_version = "numpy_lstsq_v1"
        hyperparameters: dict[str, object] = {}
        seed = 0
    elif family_key == "ridge_cross_sectional_regression":
        adapter_version = "numpy_closed_form_v1"
        hyperparameters = {"alpha": "1"}
        seed = 0
    elif family_key == "random_forest_cross_sectional_regression":
        adapter_version = "sklearn_random_forest_regressor_v1"
        hyperparameters = {
            "n_estimators": 8,
            "max_depth": 4,
            "min_samples_leaf": 2,
            "max_features": "sqrt",
            "max_samples": "1.0",
        }
        seed = 1729
    elif family_key == "lightgbm_cross_sectional_regression":
        adapter_version = "lightgbm_regressor_cpu_v1"
        hyperparameters = {
            "n_estimators": 8,
            "learning_rate": "0.05",
            "num_leaves": 7,
            "max_depth": 4,
            "min_child_samples": 5,
            "subsample": "1.0",
            "colsample_bytree": "1.0",
            "reg_alpha": "0",
            "reg_lambda": "1",
        }
        seed = 1729
    else:
        adapter_version = "xgboost_regressor_cpu_hist_v1"
        hyperparameters = {
            "n_estimators": 8,
            "learning_rate": "0.05",
            "max_depth": 4,
            "min_child_weight": "2",
            "subsample": "1.0",
            "colsample_bytree": "1.0",
            "reg_alpha": "0",
            "reg_lambda": "1",
            "gamma": "0",
        }
        seed = 1729
    semantics: dict[str, object] = {
        "adapter_key": family_key,
        "adapter_version": adapter_version,
        "observation_grid": "xnys_completed_session_daily",
        "fold_mode": "expanding_walk_forward",
        "random_split": False,
        "hyperparameters": hyperparameters,
        "seed": seed,
        "fold_policy_key": "unit_expanding_v1",
        "minimum_train_groups": 2,
        "validation_groups": 1,
        "prediction_groups": 2,
        "embargo_groups": 0,
    }
    return TrainableAggregationExecutionRequest(
        family_key=family_key,
        target=FixedSessionTarget("forward_rank_h5", 5),
        training_preset_key=f"{family_key}_preset",
        training_preset_semantics=semantics,
        feature_inputs=tuple(inputs),
        security_keys_by_asset_id=mapping,
        sessions=sessions,
        adjusted_opens=opens,
        candidate_security_ids_by_date=candidates,
        decision_cutoff_at_by_date=cutoffs,
        training_start=sessions[0],
        prediction_start=sessions[15],
        prediction_end=sessions[17],
    )
