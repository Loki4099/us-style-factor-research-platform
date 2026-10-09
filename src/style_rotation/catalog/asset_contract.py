from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.catalog.framework_contract import FactorOwnedInputPolicy, FrameworkInputPolicy
from style_rotation.core.canonical import sha256_hexdigest


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


UsageProfile = Literal["research_backtest", "production_current"]


class AssetFieldContract(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    data_type: str = Field(pattern=r"^[a-z][a-z0-9_]*(?:\[[a-z0-9_]+\])?$")
    nullable: bool
    description: str = Field(min_length=1)


class AssetEntityContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    database_table: str = Field(pattern=r"^(catalog|data)\.[a-z][a-z0-9_]*$")
    storage: str = Field(min_length=1)
    primary_key: tuple[str, ...] = Field(min_length=1)
    temporal_policy: str = Field(min_length=1)
    fields: tuple[AssetFieldContract, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_fields(self) -> Self:
        names = tuple(item.name for item in self.fields)
        _unique("asset entity field", names)
        by_name = {item.name: item for item in self.fields}
        if not set(self.primary_key).issubset(by_name):
            raise ValueError(f"Asset entity {self.key} omits a primary-key field")
        if any(by_name[name].nullable for name in self.primary_key):
            raise ValueError(f"Asset entity {self.key} has a nullable primary key")
        return self


class AssetInventoryPolicy(StrictModel):
    contract_role: Literal["schema_quality_and_usage_rules_only"]
    record_authority: Literal["activated_database_revisions"]
    hard_coded_asset_counts: Literal["forbidden"]
    hard_coded_member_lists: Literal["forbidden"]
    hard_coded_coverage_dates: Literal["forbidden"]
    current_coverage_metrics: Literal["forbidden"]
    current_asset_readiness: Literal[
        "configuration_specific_readiness_is_owned_by_research_or_product_runtime"
    ]
    unsupported_asset_claims: Literal["forbidden"]
    instrument_extensibility: Literal["open_operational_family_key_without_schema_change"]
    data_category_extensibility: Literal[
        "new_versioned_category_contract_without_asset_identity_schema_change"
    ]


class AssetIdentityPolicy(StrictModel):
    research_identity: Literal["security_sid"]
    market_identity: Literal["listing_sid"]
    provider_identifier_role: Literal["dated_lookup_only_not_identity"]
    runtime_identity_generation: Literal["forbidden"]
    ticker_reuse: Literal["separate_security_identity_or_non_overlapping_evidence_backed_intervals"]
    unknown_identity: Literal["retain_source_evidence_but_exclude_from_activated_output"]
    terminal_security: Literal["retained_with_history_and_lifecycle_not_deleted"]
    runtime_coordinate: Literal["listing_market_key_plus_security_instrument_family"]
    market_key_policy: Literal["open_canonical_operational_key"]
    instrument_family_policy: Literal["open_canonical_execution_family_not_descriptive_taxonomy"]
    descriptive_metadata_policy: Literal["separate_optional_information_never_an_execution_gate"]
    legacy_asset_id: Literal["forbidden"]


class AssetConsumptionProfile(StrictModel):
    key: UsageProfile
    purpose: str = Field(min_length=1)
    activation_semantics: Literal[
        "immutable_pinned_revision",
        "rolling_compare_and_swap_head",
    ]
    membership_semantics: str = Field(min_length=1)
    data_time_semantics: str = Field(min_length=1)
    quality_priority: str = Field(min_length=1)
    allowed_consumers: tuple[str, ...] = Field(min_length=1)
    forbidden_consumers: tuple[str, ...]
    requirements: tuple[str, ...] = Field(min_length=1)


class AssetDataBindingPolicy(StrictModel):
    contract_authority: Literal["data_contracts_component"]
    binding_shape: Literal["generic_dataset_role_to_exact_revision"]
    required_coordinates: tuple[
        Literal["data_binding_set_id"],
        Literal["dataset_role"],
        Literal["data_category"],
        Literal["dataset_key"],
        Literal["dataset_revision_id"],
        Literal["usage_profile"],
        Literal["quality_assessment_id"],
    ]
    fixed_market_only_release_columns: Literal["forbidden"]
    new_category_rule: Literal[
        "publish_versioned_category_schema_and_quality_policy_then_bind_revision"
    ]
    unsupported_category_rule: Literal["retain_raw_evidence_but_forbid_activation"]
    cross_profile_reuse: Literal[
        "allowed_only_after_independent_quality_assessment_for_each_profile"
    ]


class AssetQualityGateContract(StrictModel):
    admission_statuses: tuple[Literal["passed"], Literal["blocked"]]
    consumer_rule: Literal["only_exact_profile_passed_asset_pool_revision_is_consumable"]
    warning_rule: Literal["warnings_are_non_admission_disclosures_only"]
    subject_coverage_rule: Literal[
        "expected_rows_are_evaluated_per_listing_validity_and_membership_interval"
    ]
    missing_inside_population_interval: Literal[
        "blocker_unless_the_interval_is_released_as_evidence_backed_unavailable_or_nontradable_state"
    ]
    excluded_rows: Literal["absent_from_profile_output"]
    synthetic_fill: Literal[
        "forbidden_unless_a_separately_versioned_data_category_method_permits_it"
    ]
    common_checks: dict[str, tuple[str, ...]]
    profile_checks: dict[UsageProfile, dict[str, tuple[str, ...]]]

    @model_validator(mode="after")
    def validate_checks(self) -> Self:
        if set(self.common_checks) != {"identity", "schema", "lineage"}:
            raise ValueError("Asset common quality-gate groups are incomplete")
        if set(self.profile_checks) != {"research_backtest", "production_current"}:
            raise ValueError("Asset profile quality gates are incomplete")
        if any(not checks for checks in self.common_checks.values()):
            raise ValueError("Asset common quality-gate groups cannot be empty")
        for profile, groups in self.profile_checks.items():
            if not groups or any(not checks for checks in groups.values()):
                raise ValueError(f"Asset {profile} quality-gate groups cannot be empty")
        return self


class AssetDownstreamOutputContract(StrictModel):
    research_computation_history_boundary: Literal[
        "profile_passed_data_rows_for_securities_reached_by_the_pinned_membership_revision_with_listing_and_lifecycle_validity"
    ]
    research_population_boundary: Literal[
        "time_local_membership_intersected_with_exact_research_asset_state_intervals"
    ]
    configuration_readiness_owner: Literal["research_methods_component_and_experiment_runtime"]
    asset_layer_forbidden_decisions: tuple[
        Literal["selected_security_subset"],
        Literal["factor_warmup"],
        Literal["model_readiness"],
        Literal["strategy_breadth"],
        Literal["requested_start"],
        Literal["legal_experiment_window"],
    ]
    production_boundary: Literal[
        "profile_passed_current_rows_intersected_with_current_eligibility_snapshot"
    ]
    research_subject_identity: Literal["security_sid"]
    production_subject_identity: Literal["security_sid"]
    required_lineage: tuple[
        Literal["asset_pool_revision_id"],
        Literal["data_binding_set_id"],
        Literal["quality_gate_id"],
    ]
    out_of_scope_semantics: Literal["row_absent_not_missing"]
    downstream_quality_recheck: Literal[
        "forbidden_rely_on_pinned_profile_passed_asset_pool_revision"
    ]
    downstream_fail_closed: Literal[
        "missing_inactive_wrong_profile_or_nonpassing_revision_rejects_execution"
    ]
    production_to_research_fallback: Literal["forbidden"]


class AssetContracts(StrictModel):
    framework_inputs: FrameworkInputPolicy | FactorOwnedInputPolicy | None = None
    schema_version: Literal[
        "v0.24.asset_contracts.v5",
        "v0.25.asset_contracts.v1",
        "v0.26.asset_contracts.v1",
        "v0.30.asset_contracts.v1",
    ]
    contract_kind: Literal["assets"]
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    purpose: str = Field(min_length=1)
    inventory_policy: AssetInventoryPolicy
    identity_policy: AssetIdentityPolicy
    consumption_profiles: tuple[AssetConsumptionProfile, ...] = Field(min_length=2)
    data_binding_policy: AssetDataBindingPolicy
    entities: tuple[AssetEntityContract, ...] = Field(min_length=1)
    quality_gate: AssetQualityGateContract
    downstream_output: AssetDownstreamOutputContract

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        _unique("asset consumption profile", (item.key for item in self.consumption_profiles))
        if {item.key for item in self.consumption_profiles} != {
            "research_backtest",
            "production_current",
        }:
            raise ValueError("Asset consumption profiles are incomplete")
        _unique("asset entity key", (item.key for item in self.entities))
        _unique("asset database table", (item.database_table for item in self.entities))
        entities = {item.key: item for item in self.entities}
        expected_entities = {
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
        }
        if set(entities) != expected_entities:
            raise ValueError("Asset contract entity set is incomplete or unreferenced")
        binding_fields = {field.name for field in entities["asset_pool_data_binding"].fields}
        if not set(self.data_binding_policy.required_coordinates) <= binding_fields:
            raise ValueError("Asset Data Binding policy references an unknown entity field")
        release_fields = {field.name for field in entities["asset_pool_release"].fields}
        if not set(self.downstream_output.required_lineage) <= release_fields:
            raise ValueError("Asset downstream lineage references an unknown release field")
        forbidden_inventory_keys = {
            "securities",
            "research_collections",
            "members",
            "as_of_date",
            "asset_count",
            "member_count",
            "current_symbols",
        }
        if _nested_keys(self.model_dump(mode="json")).intersection(forbidden_inventory_keys):
            raise ValueError("Asset contract contains current inventory, dates, or count data")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_asset_contracts(path: Path) -> AssetContracts:
    return AssetContracts.model_validate_json(path.read_text(encoding="utf-8"))


def canonical_asset_contract_payload(contract: AssetContracts) -> dict[str, object]:
    return cast(dict[str, object], contract.model_dump(mode="json"))


def asset_contract_json_schema() -> dict[str, object]:
    return cast(dict[str, object], json.loads(json.dumps(AssetContracts.model_json_schema())))


def _unique(label: str, values: Iterable[object]) -> None:
    materialized = tuple(values)
    if len(materialized) != len(set(materialized)):
        raise ValueError(f"duplicate {label}")


def _nested_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value).union(*(_nested_keys(item) for item in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_nested_keys(item) for item in value), set())
    return set()
