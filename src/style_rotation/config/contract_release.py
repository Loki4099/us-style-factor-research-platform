from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ContractKind = Literal[
    "data_contracts",
    "assets",
    "factors",
    "research_methods",
    "products",
]

_EXPECTED_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "data_contracts": (),
    "assets": ("data_contracts",),
    "factors": ("data_contracts", "assets"),
    "research_methods": ("data_contracts", "assets", "factors"),
    "products": ("data_contracts", "assets", "factors", "research_methods"),
}
_FORBIDDEN_DOCUMENT_KEYS = {
    "extends",
    "inherits",
    "inheritance",
    "overlays",
    "compatibility_aliases",
    "implementation_key_rewrite",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContractComponent(StrictModel):
    kind: ContractKind
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    depends_on: tuple[ContractKind, ...]

    @model_validator(mode="after")
    def validate_path_and_dependencies(self) -> ContractComponent:
        path = PurePosixPath(self.path)
        if path.is_absolute() or ".." in path.parts or path.suffix != ".json":
            raise ValueError("Contract component path must be a confined JSON path")
        folder = "catalogs" if self.kind == "data_contracts" else "registries"
        if re.fullmatch(rf"{folder}/{self.kind}\.v[0-9]+\.[0-9]+\.[0-9]+\.json", self.path) is None:
            raise ValueError(
                f"Contract component {self.kind} must use its versioned canonical path"
            )
        if self.depends_on != _EXPECTED_DEPENDENCIES[self.kind]:
            raise ValueError(f"Contract component {self.kind} has an invalid dependency set")
        return self


class ContractGovernancePolicy(StrictModel):
    component_count: Literal[5]
    inheritance: Literal["forbidden"]
    overlays: Literal["forbidden"]
    runtime_string_rewrite: Literal["forbidden"]
    compatibility_aliases: Literal["forbidden"]
    unlisted_contract_json: Literal["forbidden"]
    obsolete_contract_retention: Literal["direct_delete"]
    legacy_identity_relabeling: Literal["forbidden"]
    replacement_sequence: Literal["build_validate_activate_delete"]
    product_contract: str = Field(pattern=r"^canonical_v[0-9]+\.[0-9]+_component$")
    cross_module_audit: Literal["wp0.6_complete", "candidate_dependency_audit"]
    freeze_status: Literal["frozen_for_implementation", "candidate_not_active"]
    change_control: Literal[
        "reopen_only_for_demonstrable_contract_error_then_revalidate_all_components"
    ]
    implementation_conformance: Literal["database_and_modules_must_conform_without_local_overlays"]


class ContractReleaseManifest(StrictModel):
    schema_version: Literal["migratory_bird.contract_release.v2"]
    contract_kind: Literal["contract_release"]
    release_key: str = Field(pattern=r"^MigratoryBird-v[0-9]+\.[0-9]+$")
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    governance: ContractGovernancePolicy
    components: tuple[ContractComponent, ...]

    @model_validator(mode="after")
    def validate_components(self) -> ContractReleaseManifest:
        major, minor, _patch = self.contract_version.split(".")
        if self.release_key != f"MigratoryBird-v{major}.{minor}":
            raise ValueError("Contract release key and version differ")
        if self.governance.product_contract != f"canonical_v{major}.{minor}_component":
            raise ValueError("Product governance identity differs from the release")
        for component in self.components:
            folder = "catalogs" if component.kind == "data_contracts" else "registries"
            expected = f"{folder}/{component.kind}.v{self.contract_version}.json"
            if component.path != expected:
                raise ValueError("Contract component path differs from the release version")
        kinds = tuple(item.kind for item in self.components)
        if kinds != (
            "data_contracts",
            "assets",
            "factors",
            "research_methods",
            "products",
        ):
            raise ValueError("Contract release must list the five components once in order")
        paths = tuple(item.path for item in self.components)
        if len(paths) != len(set(paths)):
            raise ValueError("Contract component paths must be unique")
        return self


def load_contract_release(manifest_path: Path) -> ContractReleaseManifest:
    """Validate a complete explicit release; only Current Release may activate it."""

    resolved_manifest = manifest_path.resolve()
    release_root = resolved_manifest.parent
    manifest = ContractReleaseManifest.model_validate_json(
        resolved_manifest.read_text(encoding="utf-8")
    )
    if resolved_manifest.name != f"contract_release.v{manifest.contract_version}.json":
        raise ValueError("Contract release filename differs from its declared version")
    listed_paths = {item.path for item in manifest.components}
    discovered = {
        path.relative_to(release_root).as_posix()
        for path in release_root.rglob("*.json")
        if path.resolve() != resolved_manifest
    }
    if discovered != listed_paths:
        raise ValueError(
            "Release contains an unlisted or missing contract JSON: "
            f"unlisted={sorted(discovered - listed_paths)}, "
            f"missing={sorted(listed_paths - discovered)}"
        )
    component_documents: dict[str, dict[str, Any]] = {}
    for component in manifest.components:
        path = (release_root / PurePosixPath(component.path)).resolve()
        if not path.is_relative_to(release_root):
            raise ValueError(f"Contract component escapes the release root: {component.path}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != component.sha256:
            raise ValueError(f"Contract component hash differs: {component.path}")
        document = json.loads(raw)
        if not isinstance(document, dict):
            raise ValueError(f"Contract component {component.path} must be a JSON object")
        component_documents[component.kind] = document
        if document.get("contract_kind") != component.kind:
            raise ValueError(
                f"Contract component kind differs from its release slot: {component.path}"
            )
        if document.get("contract_version") != manifest.contract_version:
            raise ValueError(
                f"Contract component version differs from its release: {component.path}"
            )
        if not isinstance(document.get("schema_version"), str):
            raise ValueError(f"Contract component schema_version is missing: {component.path}")
        retired_root_identity_keys = {
            "catalog_type",
            "catalog_version",
            "registry_version",
            "registry_key",
        }.intersection(document)
        if retired_root_identity_keys:
            raise ValueError(
                f"Contract component {component.path} retains duplicate root identity fields: "
                f"{sorted(retired_root_identity_keys)}"
            )
        _reject_retired_contract_mechanisms(document, path=component.path)
    _validate_component_schemas(component_documents)
    _validate_factor_data_references(component_documents)
    _validate_research_method_references(component_documents)
    _validate_product_references(component_documents)
    _validate_cross_module_closure(component_documents)
    return manifest


def _validate_component_schemas(documents: dict[str, dict[str, Any]]) -> None:
    """Validate every component in full before following cross-component references."""

    from style_rotation.catalog.asset_contract import AssetContracts
    from style_rotation.catalog.products import ProductRegistry
    from style_rotation.catalog.research_methods import ResearchMethodRegistry
    from style_rotation.data.contracts import DataContractsCatalog
    from style_rotation.factor.library_contracts import FactorRegistry

    DataContractsCatalog.model_validate(documents["data_contracts"])
    AssetContracts.model_validate(documents["assets"])
    FactorRegistry.model_validate(documents["factors"])
    ResearchMethodRegistry.model_validate(documents["research_methods"])
    ProductRegistry.model_validate(documents["products"])


def _validate_factor_data_references(documents: dict[str, dict[str, Any]]) -> None:
    """Fail closed when the Factor contract names a nonexistent governed field."""

    data_contract = documents["data_contracts"]
    factor_contract = documents["factors"]
    datasets = {
        item["key"]: item
        for item in data_contract.get("datasets", [])
        if isinstance(item, dict) and isinstance(item.get("key"), str)
    }
    dataset_fields = {
        key: {
            field["name"]
            for field in dataset.get("fields", [])
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        }
        for key, dataset in datasets.items()
    }
    input_contract = factor_contract.get("input_contract")
    materialization = factor_contract.get("materialization_contract")
    if not isinstance(input_contract, dict) or not isinstance(materialization, dict):
        raise ValueError("Factor contract omits its input or materialization contract")
    for binding in input_contract.get("input_bindings", []):
        if not isinstance(binding, dict):
            raise ValueError("Factor input binding must be an object")
        dataset_key = binding.get("dataset_key")
        field_name = binding.get("field_name")
        if dataset_key not in datasets or field_name not in dataset_fields[dataset_key]:
            raise ValueError(
                "Factor input binding references an unknown governed data field: "
                f"{dataset_key}.{field_name}"
            )
    outputs = materialization.get("output_datasets_by_axis")
    if not isinstance(outputs, dict) or not set(outputs.values()).issubset(datasets):
        raise ValueError("Factor output axis references an unknown governed dataset")


def _validate_research_method_references(documents: dict[str, dict[str, Any]]) -> None:
    """Validate the entire Research Method registry and all component references."""

    from style_rotation.catalog.research_methods import ResearchMethodRegistry

    registry = ResearchMethodRegistry.model_validate(documents["research_methods"])
    registry.validate_dependencies(
        data_contracts=documents["data_contracts"],
        assets=documents["assets"],
        factors=documents["factors"],
    )


def _validate_product_references(documents: dict[str, dict[str, Any]]) -> None:
    """Validate Product persistence and its complete upstream contract closure."""

    from style_rotation.catalog.products import ProductRegistry

    registry = ProductRegistry.model_validate(documents["products"])
    registry.validate_dependencies(
        data_contracts=documents["data_contracts"],
        assets=documents["assets"],
        factors=documents["factors"],
        research_methods=documents["research_methods"],
    )


def _validate_cross_module_closure(documents: dict[str, dict[str, Any]]) -> None:
    """Reject drift, orphan definitions, and profile leaks across the frozen graph."""

    data = documents["data_contracts"]
    assets = documents["assets"]
    factors = documents["factors"]
    research = documents["research_methods"]
    products = documents["products"]

    if research["contract_version"] in {"0.25.0", "0.26.0", "0.30.0"}:
        generation = "v" + ".".join(research["contract_version"].split(".")[:2])
        if any(
            not str(c["schema_version"]).startswith(generation + ".") for c in documents.values()
        ):
            raise ValueError("framework_component_schema_generation_differs")
        policies = [component.get("framework_inputs") for component in (data, assets, factors)]
        if any(p is None for p in policies) or not policies[0] == policies[1] == policies[2]:
            raise ValueError("framework_role_lineage_policy_is_not_closed")
        if research.get("framework_runtime") is None or products.get("framework_runtime") is None:
            raise ValueError("framework_research_and_product_contracts_required")
        expected_selection = (
            "factor_selection_without_user_source_configuration"
            if generation in {"v0.26", "v0.30"}
            else "each_enabled_branch_requires_explicit_source_selection_no_default"
        )
        input_policy = policies[0]
        if not isinstance(input_policy, dict) or input_policy["selection"] != expected_selection:
            raise ValueError("framework_input_policy_generation_differs")
        # Persistence wire formats evolve independently of the release. v0.30
        # preserves the v0.26 factor-selection/product configuration semantics.
        selection_generation = "v0.26" if generation == "v0.30" else generation
        schema = research["framework_runtime"]["selection_schema"]
        if schema["properties"]["schema_version"]["const"] != (
            selection_generation + ".framework_experiment.v1"
        ):
            raise ValueError("framework_selection_schema_generation_differs")
        if products["framework_runtime"]["configuration_schema"] != (
            "migratory_bird.product_framework_configuration." + selection_generation
        ):
            raise ValueError("framework_product_schema_generation_differs")
        target = next(d for d in data["datasets"] if d["key"] == "strategy_target")
        constraints = target["row_constraints"]
        if (
            "selection_buffer_uses_previous_cross_sectional_selection_unaffected_by_timing_exposure"
            not in constraints
            or "selection_buffer_uses_actual_pretrade_holdings_not_prior_target_intent"
            in constraints
        ):
            raise ValueError("framework_buffer_basis_policy_differs")
        if products["deployment"]["schedule_source"] != "union_of_explicit_framework_frequencies":
            raise ValueError("framework_product_frequency_policy_differs")
        if (
            products["promotion"]["branch_cohort"]
            != "exactly_one_framework_frequency_pair_with_both_required_cost_profiles"
        ):
            raise ValueError("framework_product_cost_cohort_policy_differs")

    data_profiles = {item["key"] for item in data["usage_profiles"]}
    asset_profiles = {item["key"] for item in assets["consumption_profiles"]}
    factor_profiles = set(factors["materialization_contract"]["usage_profiles"])
    if data_profiles != asset_profiles or data_profiles != factor_profiles:
        raise ValueError("Data, Asset, and Factor usage profiles differ")
    if research["experiment_window_policy"]["quality_floor"]["usage_profile"] not in (
        data_profiles
    ):
        raise ValueError("Research quality floor references an unknown usage profile")
    if products["deployment"]["usage_profile"] not in data_profiles:
        raise ValueError("Product deployment references an unknown usage profile")

    asset_entities = {item["key"]: item for item in assets["entities"]}
    release_fields = {field["name"] for field in asset_entities["asset_pool_release"]["fields"]}
    asset_lineage = set(assets["downstream_output"]["required_lineage"])
    factor_lineage = set(factors["input_contract"]["required_asset_pool_lineage"])
    if asset_lineage != factor_lineage or not asset_lineage <= release_fields:
        raise ValueError("Asset-to-Factor lineage is not closed")
    if factors["input_contract"]["subject_identity"] not in {
        assets["downstream_output"]["research_subject_identity"],
        assets["downstream_output"]["production_subject_identity"],
    }:
        raise ValueError("Asset-to-Factor subject identity differs")

    datasets = {item["key"]: item for item in data["datasets"]}
    factor_outputs = set(factors["materialization_contract"]["output_datasets_by_axis"].values())
    signal_inputs = set(datasets["signal_value_daily"]["input_datasets"])
    if signal_inputs != factor_outputs:
        raise ValueError("Signal Dataset does not consume both canonical Factor outputs")
    consumed_datasets = {
        dependency for dataset in datasets.values() for dependency in dataset["input_datasets"]
    }
    terminal_datasets = set(datasets) - consumed_datasets
    declared_product_outputs = {
        "product_research_evidence_daily",
        "product_recommendation_snapshot",
    }
    if products.get("timing_runtime") is not None:
        declared_product_outputs.add(products["timing_runtime"]["state_dataset"]["dataset_key"])
    if terminal_datasets != declared_product_outputs - consumed_datasets:
        raise ValueError(
            "Data contract contains an unconsumed non-terminal Dataset: "
            f"{sorted(terminal_datasets)}"
        )

    used_operators: set[str] = set()

    def collect_operators(value: Any) -> None:
        if isinstance(value, dict):
            operator = value.get("op")
            if isinstance(operator, str):
                used_operators.add(operator)
            for item in value.values():
                collect_operators(item)
        elif isinstance(value, list):
            for item in value:
                collect_operators(item)

    collect_operators(factors["definitions"])
    collect_operators(factors["input_contract"]["derived_inputs"])
    used_operators.update(research["signal_policy"]["operator_keys_by_transform"].values())
    declared_operators = {item["operator_key"] for item in factors["operator_registry"]}
    if used_operators != declared_operators:
        raise ValueError(
            "Factor operator registry contains an unknown or unreferenced operator: "
            f"unused={sorted(declared_operators - used_operators)}, "
            f"unknown={sorted(used_operators - declared_operators)}"
        )


def _reject_retired_contract_mechanisms(value: Any, *, path: str) -> None:
    if isinstance(value, dict):
        forbidden = _FORBIDDEN_DOCUMENT_KEYS.intersection(value)
        if forbidden:
            raise ValueError(
                f"Contract component {path} restores a retired mechanism: {sorted(forbidden)}"
            )
        for item in value.values():
            _reject_retired_contract_mechanisms(item, path=path)
    elif isinstance(value, list):
        for item in value:
            _reject_retired_contract_mechanisms(item, path=path)
