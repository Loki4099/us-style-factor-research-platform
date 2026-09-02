from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest

import style_rotation.runtime.product_runtime_worker as product_worker_module
from style_rotation.factor.graph_materialization import GraphFactorMaterialization
from style_rotation.factor.materialization import FactorMaterializationResult
from style_rotation.runtime.aggregation_work_runtime import (
    AggregationCalculation,
    AggregationOutputPoint,
    SignalManifestPoint,
    VerifiedAggregationInput,
)
from style_rotation.runtime.linear_trainable_aggregation import OrdinaryLeastSquaresAdapter
from style_rotation.runtime.product_runtime_pipeline import (
    ProductMemberState,
    ProductStrategyContract,
    calculate_product_target,
)
from style_rotation.runtime.product_runtime_worker import (
    _decision_document,
    _load_active_product_ensemble_state,
    _load_product_defense,
    _load_product_executable_asset_keys,
    _load_product_input_snapshot,
    _load_product_members,
    _load_product_output_defense,
    _local_aggregation_preset_key,
    _predict_product_ensemble,
    _ProductEnsembleState,
    _ProductModelMember,
    _RuntimeConfiguration,
    _v023_verified_factor_inputs,
)
from style_rotation.runtime.runtime_contract import (
    V022RuntimeContractError,
    V022RuntimeDataError,
)
from style_rotation.runtime.trainable_aggregation import FeatureSchema, TrainingMatrixRow


def test_product_runtime_decision_document_is_single_configuration_target() -> None:
    decision_date = date(2026, 8, 14)
    cutoff = datetime(2026, 8, 14, 20, tzinfo=UTC)
    members = tuple(
        ProductMemberState(
            uuid.uuid5(uuid.NAMESPACE_URL, f"worker-member:{ordinal}"),
            f"asset_{ordinal}",
            True,
        )
        for ordinal in range(4)
    )
    aggregation = AggregationCalculation(
        "flat_equal_weight_mean",
        "signal_equal_v1",
        tuple(
            AggregationOutputPoint(
                item.asset_id,
                item.asset_key,
                decision_date,
                Decimal(10 - ordinal),
                cutoff,
                "a" * 64,
                None,
            )
            for ordinal, item in enumerate(members)
        ),
        "b" * 64,
    )
    calculation = calculate_product_target(
        aggregation,
        decision_date=decision_date,
        decision_cutoff_at=cutoff,
        members=members,
        strategy=ProductStrategyContract(
            "cross_section_rank_top_k_parity",
            2,
            "formal",
            "none",
            "none",
        ),
        defense=None,
    )
    branch_id = uuid.uuid4()

    document = _decision_document(
        calculation,
        compiled_strategy_branch_id=branch_id,
        decision_cutoff_at=cutoff,
    )

    assert document["decision_session"] == "2026-08-14"
    assert document["target_identity"]["compiled_strategy_branch_id"] == str(
        branch_id
    )
    assert len(document["ordered_net_asset_targets"]) == 2
    assert document["reserve_target"]["reserve_target_weight"] == "0"
    assert document["market_price_basis"] == "raw_open_at_execution"


def test_bootstrap_research_may_use_the_published_initial_ensemble_state() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None

    with pytest.raises(V022RuntimeDataError, match="active published Ensemble State"):
        _load_active_product_ensemble_state(
            engine,
            MagicMock(),
            product_enrollment_id=uuid.uuid4(),
            decision_session_id=uuid.uuid4(),
            execution_mode="supervised",
            allow_pre_activation_state=True,
        )

    statement = str(connection.execute.call_args.args[0])
    parameters = connection.execute.call_args.args[1]
    assert "OR :allow_pre_activation_state" in statement
    assert parameters["allow_pre_activation_state"] is True


def test_current_product_ranking_does_not_require_position_defense() -> None:
    engine = MagicMock()
    configuration = MagicMock(spec=_RuntimeConfiguration)
    configuration.defense_version_id = None

    defense = _load_product_output_defense(
        engine,
        configuration,
        MagicMock(spec=GraphFactorMaterialization),
        uuid.uuid4(),
        date(2026, 8, 21),
    )

    assert defense is None
    engine.connect.assert_not_called()


def test_product_p00_uses_graph_context_materialization(monkeypatch) -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value = [
        {
            "ordinal": 0,
            "security_id": uuid.uuid4(),
            "asset_key": "risk",
            "component_role": "risk",
            "sleeve_weight": Decimal("1"),
        }
    ]
    cutoff = datetime(2026, 8, 28, 20, tzinfo=UTC)
    connection.scalar.return_value = cutoff
    asset_result = MagicMock(spec=FactorMaterializationResult)
    context_result = MagicMock(spec=FactorMaterializationResult)
    processing = GraphFactorMaterialization(
        compiled_research_graph_id=uuid.uuid4(),
        selection_fingerprint="a" * 64,
        asset_result=asset_result,
        asset_artifact_id=uuid.uuid4(),
        context_result=context_result,
        context_artifact_id=uuid.uuid4(),
        signal_result=None,
        signal_artifact_id=None,
    )
    decision = MagicMock()
    load_decision = MagicMock(return_value=decision)
    monkeypatch.setattr(
        product_worker_module, "_load_current_p00_decision", load_decision
    )
    configuration = MagicMock(spec=_RuntimeConfiguration)
    configuration.defense_version_id = uuid.uuid4()
    configuration.allocation_policy_version_id = uuid.uuid4()
    configuration.timing_variant_key = "rsp_spy63_p00_exposure"

    result = _load_product_defense(
        engine, configuration, processing, uuid.uuid4(), date(2026, 8, 28)
    )

    assert result is not None and result.precomputed_decision is decision
    assert load_decision.call_args.kwargs["materialization"] is context_result


def test_product_v023_factor_panel_adapts_exact_model_schema(tmp_path) -> None:
    decision_date = date(2026, 8, 21)
    cutoff = datetime(2026, 8, 21, 20, tzinfo=UTC)
    assets = (uuid.uuid4(), uuid.uuid4())
    factor_assets = (uuid.uuid4(), uuid.uuid4())
    cache = tmp_path / "factor-cache"
    cache.mkdir()
    pd.DataFrame(
        {
            "asset_id": [str(factor_assets[0]), str(factor_assets[1])],
            "session_date": [decision_date, decision_date],
            "core.a": [1.25, 2.5],
            "core.b": [3.75, 5.0],
        }
    ).to_parquet(cache / "part.parquet", index=False)
    manifest = cache / "manifest.json"
    manifest.write_text(
        '{"definition_ids":["core.a","core.b"],'
        '"partitions":[{"relative_path":"part.parquet","row_count":2}]}',
        encoding="utf-8",
    )
    result = FactorMaterializationResult(
        cache_key="a" * 64,
        cache_directory=cache,
        manifest_path=manifest,
        effective_start=decision_date,
        evaluation_end=decision_date,
        row_count=2,
        asset_count=2,
        definition_count=2,
        partition_count=1,
        reused=False,
        evaluation_stats=None,
    )
    processing = GraphFactorMaterialization(
        compiled_research_graph_id=uuid.uuid4(),
        selection_fingerprint="b" * 64,
        asset_result=result,
        asset_artifact_id=uuid.uuid4(),
        context_result=None,
        context_artifact_id=None,
        signal_result=None,
        signal_artifact_id=None,
    )

    inputs = _v023_verified_factor_inputs(
        processing,
        ordered_definition_ids=("core.b", "core.a"),
        asset_keys={assets[0]: "a", assets[1]: "b"},
        factor_asset_ids={assets[0]: factor_assets[0], assets[1]: factor_assets[1]},
        decision_date=decision_date,
        decision_cutoff_at=cutoff,
    )

    assert [item.feature_variant_key for item in inputs] == ["core.b", "core.a"]
    assert {point.asset_id: point.signal_value for point in inputs[0].points} == {
        assets[0]: Decimal("3.75"),
        assets[1]: Decimal("5.0"),
    }
    assert {point.asset_id: point.signal_value for point in inputs[1].points} == {
        assets[0]: Decimal("1.25"),
        assets[1]: Decimal("2.5"),
    }
    assert all(point.known_at == cutoff for item in inputs for point in item.points)


def test_product_runtime_aggregation_preset_requires_owning_family() -> None:
    assert (
        _local_aggregation_preset_key(
            "flat_equal_weight_mean", "flat_equal_weight_mean__signal_equal_v1"
        )
        == "signal_equal_v1"
    )
    with pytest.raises(V022RuntimeContractError):
        _local_aggregation_preset_key(
            "flat_equal_weight_mean", "other_family__signal_equal_v1"
        )


def test_product_runtime_loads_member_count_from_exact_snapshot_members() -> None:
    snapshot_id = uuid.uuid4()
    enrollment_id = uuid.uuid4()
    session_id = uuid.uuid4()
    activation_id = uuid.uuid4()
    dataset_id = uuid.uuid4()
    gate_id = uuid.uuid4()
    cutoff = datetime(2026, 6, 26, 20, tzinfo=UTC)
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    result = connection.execute.return_value.mappings.return_value
    result.one_or_none.return_value = {
        "product_input_snapshot_id": snapshot_id,
        "artifact_id": uuid.uuid4(),
        "snapshot_fingerprint": "a" * 64,
        "dataset_publication_id": dataset_id,
        "dataset_gate_assessment_id": gate_id,
        "input_start": date(2015, 12, 31),
        "input_end": date(2026, 6, 26),
        "decision_cutoff_at": cutoff,
        "inputs_available_at": datetime(2026, 8, 17, tzinfo=UTC),
        "snapshot_document": {
            "input_purpose": "bootstrap_research",
            "dataset_channel_activation_id": str(activation_id),
        },
        "dataset_channel_activation_id": activation_id,
        "activation_channel_key": "product_consumable",
        "activation_dataset_id": dataset_id,
        "activation_gate_id": gate_id,
        "member_count": 503,
        "status": "published",
    }

    publication = _load_product_input_snapshot(
        engine,
        product_input_snapshot_id=snapshot_id,
        product_enrollment_id=enrollment_id,
        decision_session_id=session_id,
        decision_date=date(2026, 6, 26),
        decision_cutoff_at=cutoff,
    )

    statement = str(connection.execute.call_args.args[0])
    assert "FROM product.v022_product_input_member member" in statement
    assert "activation.channel_key" in statement
    assert "activation_dependency.role='dataset_channel_activation'" in statement
    assert publication.member_count == 503


def test_product_runtime_rejects_input_without_current_activation_identity() -> None:
    snapshot_id = uuid.uuid4()
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    result = connection.execute.return_value.mappings.return_value
    result.one_or_none.return_value = {
        "product_input_snapshot_id": snapshot_id,
        "artifact_id": uuid.uuid4(),
        "snapshot_fingerprint": "a" * 64,
        "dataset_publication_id": uuid.uuid4(),
        "dataset_gate_assessment_id": uuid.uuid4(),
        "input_start": date(2015, 12, 31),
        "input_end": date(2026, 8, 28),
        "decision_cutoff_at": datetime(2026, 8, 28, 20, tzinfo=UTC),
        "inputs_available_at": datetime(2026, 8, 28, 21, tzinfo=UTC),
        "snapshot_document": {
            "input_purpose": "bootstrap_research",
            "dataset_channel_activation_id": str(uuid.uuid4()),
        },
        "dataset_channel_activation_id": None,
        "activation_channel_key": None,
        "activation_dataset_id": None,
        "activation_gate_id": None,
        "member_count": 503,
        "status": "published",
    }

    with pytest.raises(V022RuntimeContractError, match="current product_consumable"):
        _load_product_input_snapshot(
            engine,
            product_input_snapshot_id=snapshot_id,
            product_enrollment_id=uuid.uuid4(),
            decision_session_id=uuid.uuid4(),
            decision_date=date(2026, 8, 28),
            decision_cutoff_at=datetime(2026, 8, 28, 20, tzinfo=UTC),
        )


def test_product_aggregation_context_uses_only_selectable_members() -> None:
    security_id = uuid.uuid4()
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value = [
        {"security_id": security_id, "asset_key": "aapl"}
    ]

    asset_keys = _load_product_executable_asset_keys(engine, uuid.uuid4())

    statement = str(connection.execute.call_args.args[0])
    assert "AND is_selectable" in statement
    assert asset_keys == {security_id: "aapl"}


def test_product_strategy_panel_excludes_uniform_provider_exclusions() -> None:
    security_id = uuid.uuid4()
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value = [
        {
            "security_id": security_id,
            "asset_key": "aapl",
            "is_selectable": True,
        }
    ]
    connection.scalars.return_value = []

    members = _load_product_members(engine, uuid.uuid4(), uuid.uuid4())

    statement = str(connection.execute.call_args.args[0])
    assert "AND NOT member.is_uniformly_excluded" in statement
    assert len(members) == 1
    assert members[0].asset_id == security_id


def test_product_supervised_inference_uses_complete_frozen_ensemble_state() -> None:
    cutoff = datetime(2026, 8, 14, 20, tzinfo=UTC)
    decision_date = cutoff.date()
    assets = tuple(uuid.uuid5(uuid.NAMESPACE_URL, f"product-ml:{item}") for item in range(3))
    schema = FeatureSchema(("return_continuation__w120",))
    training_rows = tuple(
        TrainingMatrixRow(
            asset,
            f"asset_{ordinal}",
            date(2026, 8, 10 + day),
            cutoff,
            (Decimal(ordinal + day),),
            Decimal(ordinal + day),
            cutoff,
            date(2026, 8, 10 + day),
            date(2026, 8, 10 + day),
        )
        for day in range(2)
        for ordinal, asset in enumerate(assets)
    )
    fitted = OrdinaryLeastSquaresAdapter().fit(
        training_rows,
        feature_schema=schema,
        seed=0,
        hyperparameters={},
    )
    state = _ProductEnsembleState(
        uuid.uuid4(),
        "a" * 64,
        (
            _ProductModelMember(
                0,
                "forward_rank_h5",
                "ols_daily_expanding_v1",
                fitted.adapter_key,
                fitted.adapter_version,
                fitted.feature_schema_fingerprint,
                "b" * 64,
                fitted,
            ),
        ),
    )
    points = tuple(
        SignalManifestPoint(
            asset,
            f"asset_{ordinal}",
            decision_date,
            Decimal(ordinal),
            cutoff,
            "c" * 64,
            None,
        )
        for ordinal, asset in enumerate(assets)
    )
    input_ = VerifiedAggregationInput(
        uuid.uuid4(),
        "return_continuation__w120",
        "signal_000",
        0,
        uuid.uuid4(),
        uuid.uuid4(),
        "d" * 64,
        points,
    )
    configuration = _RuntimeConfiguration(
        compiled_strategy_branch_id=uuid.uuid4(),
        catalog_release_id=uuid.uuid4(),
        aggregation_family_key="ols_cross_sectional_regression",
        aggregation_parameter_preset_key=None,
        aggregation_recipe=None,
        strategy=ProductStrategyContract(
            "cross_section_rank_top_k_parity", 2, "formal", "none", "none"
        ),
        defense_version_id=None,
        timing_policy_version_id=None,
        allocation_policy_version_id=None,
        timing_variant_key=None,
        execution_mode="supervised",
        model_feature_definition_ids=("return_continuation__w120",),
    )

    calculation = _predict_product_ensemble(
        configuration,
        (input_,),
        state,
        decision_date=decision_date,
        decision_cutoff_at=cutoff,
    )

    assert calculation.family_key == "ols_cross_sectional_regression"
    assert {item.asset_id: item.signal_value for item in calculation.points} == {
        assets[0]: Decimal("-1.000000000000000000"),
        assets[1]: Decimal("0E-18"),
        assets[2]: Decimal("1.000000000000000000"),
    }
    assert all(item.input_revision == state.state_fingerprint for item in calculation.points)
