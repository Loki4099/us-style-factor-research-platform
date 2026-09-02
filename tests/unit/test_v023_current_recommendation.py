import inspect
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest

from style_rotation.product.current_recommendation import (
    RecommendationMember,
    RecommendationWorkLedger,
    _validate_current_input_identity,
    _validate_runtime_configuration_closure,
    validate_recommendation_members,
)
from style_rotation.runtime.product_recommendation_worker import _bootstrap_context


def test_recommendation_claim_locks_only_the_work_row() -> None:
    source = inspect.getsource(RecommendationWorkLedger.claim)

    assert "FOR UPDATE OF work SKIP LOCKED" in source
    assert "work.attempt_count<:max_attempts" in source
    assert "root_cause_document->>'retryable'" in source


def test_recommendation_lease_renewal_requires_an_unexpired_fence() -> None:
    source = inspect.getsource(RecommendationWorkLedger.renew)

    assert "require_unexpired=False" not in source


def test_bootstrap_context_reads_input_purpose_from_the_frozen_document() -> None:
    source = inspect.getsource(_bootstrap_context)

    assert "input.snapshot_document->>'input_purpose'='bootstrap_research'" in source
    assert "input.input_purpose" not in source


def _current_input(*, purpose: str = "bootstrap_research") -> dict[str, Any]:
    activation_id = uuid4()
    dataset_id = uuid4()
    gate_id = uuid4()
    session = date(2026, 8, 28)
    cutoff = datetime(2026, 8, 28, 20, tzinfo=UTC)
    return {
        "snapshot_document": {
            "input_purpose": purpose,
            "dataset_channel_activation_id": str(activation_id),
            "dataset_publication_id": str(dataset_id),
        },
        "dataset_channel_activation_id": activation_id,
        "activation_channel_key": "product_consumable",
        "activation_dataset_id": dataset_id,
        "dataset_publication_id": dataset_id,
        "activation_gate_id": gate_id,
        "activation_activated_at": cutoff,
        "dataset_gate_assessment_id": gate_id,
        "input_end": session,
        "session_date": session,
        "input_decision_cutoff_at": cutoff,
        "decision_cutoff_at": cutoff,
        "data_known_at": datetime(2026, 8, 28, 21, tzinfo=UTC),
    }


def test_recommendation_requires_current_product_consumable_input() -> None:
    _validate_current_input_identity(
        _current_input(), source_kind="bootstrap_research"
    )

    backtest_like = _current_input()
    backtest_like["activation_channel_key"] = "research_backtest"
    with pytest.raises(ValueError, match="current product_consumable"):
        _validate_current_input_identity(
            backtest_like, source_kind="bootstrap_research"
        )


def test_recommendation_input_purpose_matches_bootstrap_or_oos() -> None:
    with pytest.raises(ValueError, match="current product_consumable"):
        _validate_current_input_identity(
            _current_input(purpose="prospective_oos"),
            source_kind="bootstrap_research",
        )
    _validate_current_input_identity(
        _current_input(purpose="prospective_oos"),
        source_kind="completed_oos_decision",
    )


def _risk(ordinal: int, rank: int, weight: str, *, selected: bool = True):
    return RecommendationMember(
        ordinal,
        "risk",
        uuid4(),
        f"asset_{rank}",
        uuid4(),
        uuid4(),
        rank,
        Decimal(rank),
        selected,
        False,
        Decimal(weight),
    )


def _reserve(ordinal: int, weight: str):
    return RecommendationMember(
        ordinal,
        "reserve",
        None,
        "__reserve__",
        None,
        None,
        None,
        None,
        Decimal(weight) > 0,
        False,
        Decimal(weight),
    )


def test_recommendation_members_freeze_full_ranking_and_exact_target_sum() -> None:
    members = (
        _risk(0, 1, "0.45"),
        _risk(1, 2, "0.45"),
        _risk(2, 3, "0", selected=False),
        _reserve(3, "0.10"),
    )

    validate_recommendation_members(members)


def test_recommendation_members_reject_missing_rank_or_weight_drift() -> None:
    with pytest.raises(ValueError, match="ranks"):
        validate_recommendation_members(
            (_risk(0, 1, "0.5"), _risk(1, 3, "0.4"), _reserve(2, "0.1"))
        )
    with pytest.raises(ValueError, match="sum exactly"):
        validate_recommendation_members((_risk(0, 1, "0.8"), _reserve(1, "0.1")))


def _runtime_closure(*, defended: bool, supervised: bool = True) -> Any:
    execution_version_id = uuid4()
    return cast(Any, {
        "execution_version_id": execution_version_id,
        "aggregation_execution_mode": "supervised" if supervised else "deterministic",
        "aggregation_input_roles": [
            "runtime_execution",
            "processing_manifest",
            *(["active_model_state"] if supervised else []),
        ],
        "aggregation_input_count": 3 if supervised else 2,
        "aggregation_model_state_execution_version_id": (
            execution_version_id if supervised else None
        ),
        "defense_version_id": uuid4() if defended else None,
        "defense_artifact_id": uuid4() if defended else None,
        "timing_policy_version_id": uuid4() if defended else None,
        "allocation_policy_version_id": uuid4() if defended else None,
        "strategy_input_roles": ["runtime_execution", "aggregation_output"],
        "defense_input_roles": ["runtime_execution"] if defended else [],
        "merge_input_roles": [
            "runtime_execution",
            "strategy_target",
            *(["defense_decision"] if defended else []),
        ],
        "strategy_input_count": 2,
        "merge_input_count": 3 if defended else 2,
    })


@pytest.mark.parametrize("defended", [False, True])
def test_recommendation_runtime_requires_exact_stage_closure(defended: bool) -> None:
    _validate_runtime_configuration_closure(_runtime_closure(defended=defended))


def test_recommendation_runtime_rejects_missing_frozen_defense_stage() -> None:
    source = _runtime_closure(defended=True)
    source["defense_artifact_id"] = None

    with pytest.raises(ValueError, match="defense stage"):
        _validate_runtime_configuration_closure(source)


def test_recommendation_runtime_requires_exact_supervised_model_state() -> None:
    source = _runtime_closure(defended=False)
    source["aggregation_model_state_execution_version_id"] = uuid4()

    with pytest.raises(ValueError, match="exact final Model State"):
        _validate_runtime_configuration_closure(source)


def test_recommendation_runtime_rejects_model_state_for_deterministic_mode() -> None:
    source = _runtime_closure(defended=False, supervised=False)
    source["aggregation_input_roles"].append("active_model_state")
    source["aggregation_input_count"] = 3
    source["aggregation_model_state_execution_version_id"] = source[
        "execution_version_id"
    ]

    with pytest.raises(ValueError, match="deterministic Aggregation"):
        _validate_runtime_configuration_closure(source)
