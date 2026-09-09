from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import (
    ProductAssetSelectionIdentity,
    ProductRecommendationMember,
    ProductRecommendationRecord,
    ProductResearchEvidence,
    ProductResearchEvidencePartition,
    ProductVersionIdentity,
)

ROOT = Path(__file__).resolve().parents[2]
PRODUCTS = ROOT / "v0.24" / "registries" / "products.v0.24.0.json"


def _partitions() -> tuple[ProductResearchEvidencePartition, ...]:
    return tuple(
        ProductResearchEvidencePartition(
            cost_profile_key=cost,
            object_uri=f"product/evidence/{cost}.parquet",
            payload_hash=character * 64,
            row_count=10,
            coverage_start=date(2020, 1, 2),
            coverage_end=date(2020, 1, 15),
        )
        for cost, character in (
            ("standard_10bps_per_side", "a"),
            ("stress_20bps_per_side", "b"),
        )
    )


def _evidence() -> ProductResearchEvidence:
    return ProductResearchEvidence(
        source_experiment_identity="experiment-task:fixture",
        source_plan_fingerprint="c" * 64,
        decision_schedule_key="weekly",
        market_execution_environment_key="us_etf_v1",
        benchmark_policy_key="spy_total_return",
        benchmark_subject_security_key="v024:spy",
        benchmark_dataset_revision_id=uuid.uuid4(),
        coverage_start=date(2020, 1, 2),
        coverage_end=date(2020, 1, 15),
        manifest_uri="product/evidence/manifest.json",
        manifest_hash="d" * 64,
        resolved_configuration={"asset_selection_mode": "subset"},
        metrics_document={"standard_10bps_per_side": {"cagr": 0.1}},
        evaluation_windows={"full": ["2020-01-02", "2020-01-15"]},
        lineage_document={"run_context_id": "e" * 64},
        warning_codes=("historical_membership_retrospective",),
        partitions=_partitions(),
        promoted_at=datetime(2026, 9, 8, tzinfo=UTC),
    )


def _version_identity(*, stable_product_key: str) -> ProductVersionIdentity:
    evidence = _evidence()
    return ProductVersionIdentity(
        stable_product_key=stable_product_key,
        contract_release_sha256="f" * 64,
        product_research_evidence_fingerprint=evidence.evidence_fingerprint,
        research_asset_pool_revision_id=uuid.uuid4(),
        factor_definition_ids=("core.total_return.w5",),
        signal_transformation_fingerprints=("1" * 64,),
        model_family_and_preset_keys=("ridge:default",),
        strategy_and_defense_preset_keys=("top_k:k3",),
        decision_schedule_key="weekly",
        backtest_policy_key="daily_self_financing_total_return_v1",
        market_execution_environment_key="us_etf_v1",
        benchmark_policy_key="spy_total_return",
        research_asset_selection_identity=ProductAssetSelectionIdentity(mode="all_pool"),
        production_activation_channel="production_us_etf_exact20",
        production_asset_selection_identity=ProductAssetSelectionIdentity(mode="all_pool"),
        resolved_configuration={"target_k": 3},
    )


def test_product_tables_form_one_owned_schema_with_operational_run_state() -> None:
    names = set(V024_METADATA.tables)

    assert {
        "product.product_definition",
        "product.product_version",
        "product.research_evidence",
        "product.research_evidence_partition",
        "product.deployment",
        "product.model_state",
        "product.recommendation",
        "product.recommendation_member",
        "product.recommendation_head",
        "ops.product_run",
    } <= names


def test_product_version_physical_identity_matches_the_frozen_contract() -> None:
    contract = json.loads(PRODUCTS.read_text(encoding="utf-8"))
    columns = set(V024_METADATA.tables["product.product_version"].c.keys())

    assert set(contract["identity"]["semantic_identity_fields"]) <= columns
    assert "stable_product_key" in contract["identity"]["semantic_identity_fields"]
    model_state_columns = set(V024_METADATA.tables["product.model_state"].c.keys())
    assert set(contract["model_refresh"]["persisted_state_dataset"]["required_fields"]) <= (
        model_state_columns
    )
    signal_foreign_keys = {
        element.target_fullname
        for constraint in V024_METADATA.tables["product.model_state"].foreign_key_constraints
        for element in constraint.elements
    }
    assert "data.dataset_revision.dataset_revision_id" not in signal_foreign_keys
    recommendation_columns = set(V024_METADATA.tables["product.recommendation"].c.keys())
    recommendation_columns.update(
        V024_METADATA.tables["product.recommendation_member"].c.keys()
    )
    assert set(contract["recommendation"]["dataset"]["required_fields"]) <= (
        recommendation_columns
    )


def test_product_evidence_identity_excludes_storage_and_promotion_time() -> None:
    evidence = _evidence()
    relocated = evidence.model_copy(
        update={
            "manifest_uri": "another/location/manifest.json",
            "manifest_hash": "9" * 64,
            "promoted_at": datetime(2027, 1, 1, tzinfo=UTC),
            "partitions": tuple(
                item.model_copy(
                    update={
                        "object_uri": f"relocated/{item.cost_profile_key}.parquet",
                        "payload_hash": "8" * 64,
                    }
                )
                for item in evidence.partitions
            ),
        }
    )

    assert relocated.evidence_fingerprint == evidence.evidence_fingerprint


def test_product_evidence_identity_changes_with_source_result_lineage() -> None:
    evidence = _evidence()
    changed = evidence.model_copy(
        update={
            "lineage_document": {
                **evidence.lineage_document,
                "backtest_result_fingerprint": "9" * 64,
            }
        }
    )

    assert changed.evidence_fingerprint != evidence.evidence_fingerprint


def test_same_research_evidence_may_be_owned_by_distinct_product_versions() -> None:
    evidence_table = V024_METADATA.tables["product.research_evidence"]
    unique_column_sets = {
        tuple(column.name for column in constraint.columns)
        for constraint in evidence_table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }

    assert ("product_version_id",) in unique_column_sets
    assert ("evidence_fingerprint",) not in unique_column_sets


def test_product_evidence_requires_two_aligned_cost_profiles() -> None:
    evidence = _evidence()

    assert evidence.row_count == 20
    assert len(evidence.evidence_fingerprint) == 64
    with pytest.raises(ValidationError, match="both canonical cost profiles"):
        ProductResearchEvidence(
            **{
                **evidence.model_dump(),
                "partitions": (evidence.partitions[0],),
            }
        )


def test_product_selection_preserves_dynamic_pool_or_exact_subset() -> None:
    first, second = sorted((uuid.uuid4(), uuid.uuid4()), key=str)

    assert ProductAssetSelectionIdentity(mode="all_pool").security_sids == ()
    subset = ProductAssetSelectionIdentity(
        mode="subset",
        security_sids=(first, second),
    )
    assert subset.security_sids == (first, second)
    with pytest.raises(ValidationError, match="cannot store a fixed member list"):
        ProductAssetSelectionIdentity(mode="all_pool", security_sids=(first,))


def test_product_version_rejects_a_different_production_subset() -> None:
    evidence = _evidence()
    first, second = sorted((uuid.uuid4(), uuid.uuid4()), key=str)

    with pytest.raises(ValidationError, match="subsets differ"):
        ProductVersionIdentity(
            stable_product_key="fixture_product",
            contract_release_sha256="f" * 64,
            product_research_evidence_fingerprint=evidence.evidence_fingerprint,
            research_asset_pool_revision_id=uuid.uuid4(),
            factor_definition_ids=("core.total_return.w5",),
            signal_transformation_fingerprints=("1" * 64,),
            model_family_and_preset_keys=("ridge:default",),
            strategy_and_defense_preset_keys=("top_k:k3",),
            decision_schedule_key="weekly",
            backtest_policy_key="daily_self_financing_total_return_v1",
            market_execution_environment_key="us_etf_v1",
            benchmark_policy_key="spy_total_return",
            research_asset_selection_identity=ProductAssetSelectionIdentity(
                mode="subset", security_sids=(first,)
            ),
            production_activation_channel="production_us_etf_exact20",
            production_asset_selection_identity=ProductAssetSelectionIdentity(
                mode="subset", security_sids=(second,)
            ),
            resolved_configuration={"target_k": 3},
        )


def test_product_version_identity_is_scoped_by_stable_product_key() -> None:
    first = _version_identity(stable_product_key="first_product")
    second = ProductVersionIdentity.model_validate(
        {
            **first.model_dump(mode="json"),
            "stable_product_key": "second_product",
        }
    )

    assert first.semantic_fingerprint != second.semantic_fingerprint


def test_product_version_fingerprint_uses_only_contract_identity_fields() -> None:
    version = _version_identity(stable_product_key="fixture_product")
    audit_payload_changed = ProductVersionIdentity.model_validate(
        {
            **version.model_dump(mode="json"),
            "resolved_configuration": {"target_k": 3, "display_note": "changed"},
        }
    )

    assert version.semantic_fingerprint == audit_payload_changed.semantic_fingerprint


def test_product_recommendation_is_one_complete_advisory_allocation() -> None:
    recommendation = ProductRecommendationRecord(
        product_version_id=uuid.uuid4(),
        decision_session=date(2026, 9, 4),
        decision_cutoff_at=datetime(2026, 9, 4, 21, tzinfo=UTC),
        data_known_at=datetime(2026, 9, 4, 20, tzinfo=UTC),
        published_at=datetime(2026, 9, 4, 21, 5, tzinfo=UTC),
        effective_session=date(2026, 9, 8),
        asset_pool_revision_id=uuid.uuid4(),
        quality_gate_id=uuid.uuid4(),
        schedule_id=uuid.uuid4(),
        signal_transformation_fingerprint="2" * 64,
        strategy_identity="3" * 64,
        warning_codes=("production_history_limited",),
        members=(
            ProductRecommendationMember(
                member_role="reserve",
                member_key="cash",
                reserve_balance_key="constant_nav_one_v1",
                selected=True,
                retained_by_buffer=False,
                target_weight=0.4,
            ),
            ProductRecommendationMember(
                member_role="risk",
                member_key="risk:fixture",
                security_sid=uuid.uuid4(),
                rank=1,
                score=0.8,
                selected=True,
                retained_by_buffer=False,
                target_weight=0.6,
            ),
        ),
    )

    assert len(recommendation.recommendation_fingerprint) == 64
    assert sum(item.target_weight for item in recommendation.members) == pytest.approx(1.0)
