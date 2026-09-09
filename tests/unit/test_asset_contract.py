from __future__ import annotations

import json
from pathlib import Path

import pytest

from style_rotation.catalog.asset_contract import AssetContracts, load_asset_contracts

CONTRACT_PATH = Path("v0.24/registries/assets.v0.24.0.json")


def _document() -> dict[str, object]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def test_asset_contract_governs_quality_not_current_inventory() -> None:
    contract = load_asset_contracts(CONTRACT_PATH)
    raw = _document()

    assert contract.schema_version == "v0.24.asset_contracts.v5"
    assert contract.inventory_policy.record_authority == "activated_database_revisions"
    assert contract.inventory_policy.hard_coded_asset_counts == "forbidden"
    assert contract.inventory_policy.hard_coded_member_lists == "forbidden"
    assert not {
        "securities",
        "research_collections",
        "as_of_date",
        "asset_count",
        "member_count",
        "current_symbols",
    }.intersection(raw)


def test_asset_contract_has_separate_research_and_production_profiles() -> None:
    profiles = {
        item.key: item for item in load_asset_contracts(CONTRACT_PATH).consumption_profiles
    }

    assert set(profiles) == {"research_backtest", "production_current"}
    assert profiles["research_backtest"].activation_semantics == (
        "immutable_pinned_revision"
    )
    assert profiles["production_current"].activation_semantics == (
        "rolling_compare_and_swap_head"
    )
    assert "historical_population_backtest" in profiles[
        "production_current"
    ].forbidden_consumers
    expected = (
        "current_history_coverage_and_continuity_are_exposed_without_"
        "assuming_a_product_lookback"
    )
    assert expected in profiles["production_current"].requirements


def test_asset_entities_cover_identity_profile_qualification_and_release() -> None:
    contract = load_asset_contracts(CONTRACT_PATH)

    assert tuple(item.key for item in contract.entities) == (
        "security",
        "listing",
        "identifier_interval",
        "universe_definition",
        "universe_membership_interval",
        "security_lifecycle_event",
        "asset_pool_data_binding",
        "research_asset_state_interval",
        "production_eligibility_snapshot",
        "quality_gate_assessment",
        "asset_pool_release",
    )
    assert len({item.database_table for item in contract.entities}) == len(contract.entities)
    binding = next(item for item in contract.entities if item.key == "asset_pool_data_binding")
    assert {field.name for field in binding.fields} >= {
        "data_category",
        "dataset_revision_id",
        "usage_profile",
        "quality_assessment_id",
    }
    state = next(item for item in contract.entities if item.key == "research_asset_state_interval")
    fields = {field.name for field in state.fields}
    assert "has_usable_market_data" in fields
    assert not {"is_warmup_ready", "is_selectable"}.intersection(fields)


def test_runtime_coordinate_is_operational_and_description_is_not_a_gate() -> None:
    contract = load_asset_contracts(CONTRACT_PATH)
    entities = {item.key: item for item in contract.entities}
    security_fields = {field.name for field in entities["security"].fields}
    listing_fields = {field.name for field in entities["listing"].fields}

    assert "instrument_family" in security_fields
    assert not {"asset_class", "instrument_type", "sector"}.intersection(
        security_fields
    )
    assert "market_key" in listing_fields
    assert contract.identity_policy.descriptive_metadata_policy == (
        "separate_optional_information_never_an_execution_gate"
    )


def test_quality_gate_requires_common_and_profile_specific_admission() -> None:
    gate = load_asset_contracts(CONTRACT_PATH).quality_gate

    assert gate.admission_statuses == ("passed", "blocked")
    assert gate.warning_rule == "warnings_are_non_admission_disclosures_only"
    assert set(gate.common_checks) == {"identity", "schema", "lineage"}
    assert set(gate.profile_checks) == {"research_backtest", "production_current"}
    assert set(gate.profile_checks["research_backtest"]) == {
        "membership",
        "history",
        "lifecycle",
        "reproducibility",
    }
    assert set(gate.profile_checks["production_current"]) == {
        "membership",
        "freshness",
        "history",
        "operations",
        "lifecycle",
    }


def test_research_and_production_boundaries_cannot_be_substituted() -> None:
    output = load_asset_contracts(CONTRACT_PATH).downstream_output

    assert output.research_subject_identity == "security_sid"
    assert output.production_subject_identity == "security_sid"
    assert output.required_lineage == (
        "asset_pool_revision_id",
        "data_binding_set_id",
        "quality_gate_id",
    )
    assert output.production_to_research_fallback == "forbidden"
    assert output.configuration_readiness_owner == (
        "research_methods_component_and_experiment_runtime"
    )
    assert set(output.asset_layer_forbidden_decisions) == {
        "selected_security_subset",
        "factor_warmup",
        "model_readiness",
        "strategy_breadth",
        "requested_start",
        "legal_experiment_window",
    }


def test_contract_rejects_inventory_and_incomplete_profile_gate() -> None:
    payload = _document()
    payload["securities"] = []
    with pytest.raises(ValueError):
        AssetContracts.model_validate(payload)

    payload = _document()
    del payload["quality_gate"]["profile_checks"]["production_current"]  # type: ignore[index]
    with pytest.raises(ValueError, match="profile quality gates are incomplete"):
        AssetContracts.model_validate(payload)
