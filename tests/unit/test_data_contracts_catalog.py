from __future__ import annotations

import json
from pathlib import Path

import pytest

from style_rotation.data.contracts import DataContractsCatalog

CATALOG = Path("v0.24/catalogs/data_contracts.v0.24.0.json")


def _document() -> dict[str, object]:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _catalog() -> DataContractsCatalog:
    return DataContractsCatalog.model_validate(_document())


def test_catalog_is_the_only_v024_authority_and_has_two_usage_profiles() -> None:
    catalog = _catalog()

    assert catalog.schema_version == "v0.24.data_contracts.v4"
    assert catalog.contract_version == "0.24.0"
    assert catalog.contract_scope_policy.authority == (
        "this_catalog_is_the_only_v0.24_data_contract_authority"
    )
    assert {item.key for item in catalog.usage_profiles} == {
        "research_backtest",
        "production_current",
    }
    production = next(item for item in catalog.usage_profiles if item.key == "production_current")
    assert "without_assuming_a_product_lookback" in production.history_requirement
    assert "asset_data_quality_status_as_product_configuration_readiness" in (
        production.forbidden_substitution
    )


def test_daily_ohlcv_series_is_listing_grained_not_etf_inventory_grained() -> None:
    catalog = _catalog()
    series = {item.key: item for item in catalog.series}
    market = series["us_listing_daily_ohlcv"]

    assert "us_etf_daily_market" not in series
    assert market.subject_type == "asset_listing"
    assert market.subject_identity == "listing_sid"
    assert market.version.version_number == 1
    assert market.version.request_template["include_adjusted_close"] is True
    assert market.version.request_template["period2"] == "exclusive_utc_end"
    assert (
        market.version.field_mapping["chart.indicators.adjclose.adjclose"]
        == "provider_adj_close_evidence"
    )
    assert "exact response is known at fetched_at" in market.version.availability_semantics


def test_dataset_revision_is_usage_neutral_and_profiles_qualify_independently() -> None:
    policy = _catalog().dataset_revision_envelope_policy

    assert policy.content_revision == "immutable_content_addressed_and_usage_neutral"
    assert "one_profile_never_implies_the_other" in policy.qualification_rule
    assert "per_listing" in policy.subject_coverage_rule
    assert "prior_head" in policy.production_activation_rule


def test_daily_ohlcv_quality_has_common_research_and_production_gates() -> None:
    policy = _catalog().daily_ohlcv_quality_policy

    assert policy.admission_statuses == ("passed", "blocked")
    assert policy.warning_activation == "forbidden"
    assert set(policy.common_checks) == {
        "identity",
        "schema",
        "price",
        "volume_currency",
        "calendar",
        "corporate_actions",
        "lineage",
    }
    assert set(policy.profile_checks["research_backtest"]) == {
        "membership",
        "history",
        "reproducibility",
    }
    assert set(policy.profile_checks["production_current"]) == {
        "freshness",
        "history",
        "operations",
    }
    assert "product_configuration_readiness_is_resolved_from_the_exact_product_dependencies" in (
        policy.profile_checks["production_current"]["history"]
    )


def test_market_dataset_has_one_canonical_schema_for_stocks_and_etfs() -> None:
    market = next(item for item in _catalog().datasets if item.key == "market_daily_bar")
    fields = {field.name for field in market.fields}

    assert market.data_category == "daily_ohlcv_market_bar"
    assert market.allowed_usage_profiles == (
        "research_backtest",
        "production_current",
    )
    assert market.subject_identity == "listing_sid"
    assert market.primary_key == ("listing_sid", "session_date")
    assert market.source_series == ("us_listing_daily_ohlcv",)
    assert {
        "security_sid",
        "currency",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
        "open_adj",
        "high_adj",
        "low_adj",
        "close_adj",
        "source_as_of_at",
        "source_row_fingerprint",
    } <= fields
    assert "asset_id" not in fields
    assert "provider_adj_close_evidence" not in fields


def test_storage_contract_uses_stable_incremental_partitions() -> None:
    storage = _catalog().storage_retention_policy

    assert "stable_listing_bucket" in storage.canonical_dataset
    assert "stable_hash_of_listing_sid" in storage.partition_assignment
    assert "affected_partitions" in storage.incremental_revision
    assert "deduplicated_exact_contributing_snapshots" in storage.lineage_manifest


def test_source_snapshot_roles_reference_the_unique_json_schema() -> None:
    snapshot = _catalog().source_snapshot_schema
    names = {field.name for field in snapshot.fields}

    assert snapshot.payload_policy == "exact_provider_response_bytes"
    assert set(snapshot.field_roles.values()) <= names
    assert snapshot.field_roles["knowledge_cutoff"] == "as_of_at"


def test_reviewed_history_import_cannot_masquerade_as_provider_raw_or_pit() -> None:
    catalog = _catalog()
    qualified = catalog.qualified_import_schema
    names = {field.name for field in qualified.fields}

    assert qualified.payload_policy != "exact_provider_response_bytes"
    assert qualified.field_roles["approval_evidence"] == "approval_document"
    assert {
        "source_system_key",
        "source_release_key",
        "source_schema_fingerprint",
        "extraction_fingerprint",
        "knowledge_cutoff_at",
        "reconciliation_document",
        "approval_document",
    } <= names
    assert "never_relabelled_as_provider_raw" in (
        catalog.storage_retention_policy.qualified_import_snapshot
    )


def test_data_contract_delegates_semantic_identity_to_one_module_authority() -> None:
    catalog = _catalog()
    policy = catalog.artifact_identity_boundary_policy

    assert policy.dataset_revision_identity_authority == "data_contracts"
    assert policy.factor_materialization_identity_authority == "factors"
    assert policy.research_runtime_identity_authority == "research_methods"
    assert policy.product_runtime_identity_authority == "products"
    assert "training_context_identity_fields" not in catalog.model_dump(mode="json")


def test_factor_outputs_are_profile_qualified_and_store_context_once() -> None:
    datasets = {item.key: item for item in _catalog().datasets}
    values = datasets["factor_value_daily"]
    context = datasets["factor_context_value_daily"]

    assert values.allowed_usage_profiles == (
        "research_backtest",
        "production_current",
    )
    assert context.allowed_usage_profiles == values.allowed_usage_profiles
    assert values.storage == "long_term_partitioned_parquet"
    assert context.storage == "long_term_partitioned_parquet"
    assert context.subject_identity == "factor_definition_id"
    assert context.primary_key == ("factor_definition_id", "session_date")
    assert "security_sid" not in {field.name for field in context.fields}
    assert any("stored_once" in rule for rule in context.row_constraints)


def test_catalog_rejects_inventory_descriptions() -> None:
    payload = _document()
    payload["asset_count"] = 112

    with pytest.raises(ValueError, match="current inventory"):
        DataContractsCatalog.model_validate(payload)


def test_catalog_rejects_unknown_references_and_dependency_cycles() -> None:
    payload = _document()
    datasets = {item["key"]: item for item in payload["datasets"]}  # type: ignore[index]
    datasets["factor_value_daily"]["input_datasets"] = ["not_a_dataset"]
    with pytest.raises(ValueError, match="unknown input dataset"):
        DataContractsCatalog.model_validate(payload)

    payload = _document()
    datasets = {item["key"]: item for item in payload["datasets"]}  # type: ignore[index]
    datasets["market_daily_bar"]["input_datasets"] = ["backtest_result"]
    with pytest.raises(ValueError, match="cycle"):
        DataContractsCatalog.model_validate(payload)


def test_catalog_rejects_invalid_schema_and_profile_gate() -> None:
    payload = _document()
    datasets = {item["key"]: item for item in payload["datasets"]}  # type: ignore[index]
    datasets["market_daily_bar"]["fields"][0]["nullable"] = True
    with pytest.raises(ValueError, match="Primary-key fields must be non-nullable"):
        DataContractsCatalog.model_validate(payload)

    payload = _document()
    del payload["daily_ohlcv_quality_policy"]["profile_checks"][  # type: ignore[index]
        "production_current"
    ]
    with pytest.raises(ValueError, match="profile quality gates are incomplete"):
        DataContractsCatalog.model_validate(payload)


def test_provider_adjusted_close_cannot_enter_canonical_dataset() -> None:
    payload = _document()
    datasets = {item["key"]: item for item in payload["datasets"]}  # type: ignore[index]
    datasets["market_daily_bar"]["fields"].append(
        {
            "name": "provider_adj_close_evidence",
            "data_type": "float64",
            "nullable": True,
            "description": "Provider evidence must remain outside canonical data.",
        }
    )

    with pytest.raises(ValueError, match="Provider adjusted close is forbidden"):
        DataContractsCatalog.model_validate(payload)


def test_python_validator_does_not_duplicate_the_json_dataset_schema() -> None:
    source = Path("src/style_rotation/data/contracts.py").read_text(encoding="utf-8")

    assert "_DATASET_FIELDS" not in source
    assert "_DATASET_INPUTS" not in source
    assert "_DATASET_SOURCES" not in source
    assert "_DATASET_CONSTRAINTS" not in source
