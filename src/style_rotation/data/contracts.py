from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.catalog.framework_contract import FactorOwnedInputPolicy, FrameworkInputPolicy

UsageProfile = Literal["research_backtest", "production_current"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContractScopePolicy(StrictModel):
    authority: str = Field(
        pattern=r"^this_catalog_is_the_only_v[0-9]+\.[0-9]+_data_contract_authority$"
    )
    governs: tuple[str, ...] = Field(min_length=1)
    forbidden_inventory_constants: tuple[str, ...] = Field(min_length=1)
    category_extension_rule: str
    unsupported_category_rule: str


class DataUsageProfileContract(StrictModel):
    key: UsageProfile
    revision_selection: str
    membership_semantics: str
    temporal_priority: str
    history_requirement: str
    quality_priority: tuple[str, ...] = Field(min_length=1)
    consumer_boundary: tuple[str, ...] = Field(min_length=1)
    forbidden_substitution: tuple[str, ...] = Field(min_length=1)


class DatasetRevisionEnvelopePolicy(StrictModel):
    content_revision: str
    required_coordinates: tuple[str, ...] = Field(min_length=1)
    event_time_rule: str
    knowledge_time_rule: str
    qualification_rule: str
    subject_coverage_rule: str
    input_lineage_rule: str
    research_activation_rule: str
    production_activation_rule: str


class ProviderContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    provider_type: str
    homepage: str
    terms_note: str


class SeriesVersionContract(StrictModel):
    version_number: int = Field(ge=1)
    provider: str
    provider_series_key: str
    interval_unit: str
    interval_count: int = Field(ge=1)
    calendar_key: str
    timestamp_semantics: str
    availability_semantics: str
    parser_version: str
    request_template: dict[str, Any]
    field_mapping: dict[str, str] = Field(min_length=1)


class SeriesContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    description: str
    subject_type: str
    subject_identity: str
    value_kind: str
    price_role: str
    version: SeriesVersionContract


class CleaningContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    description: str
    version_number: int = Field(ge=1)
    implementation_key: str
    implementation_version: str
    configuration: dict[str, Any]


class SubjectIdentityPolicy(StrictModel):
    market_bar: str
    downstream_security_output: str
    reference_series: str
    calendar_session: str


class CanonicalPricePolicy(StrictModel):
    canonical_price: str
    calculation_price: str
    backtest_price: str
    provider_adjusted_close: str
    provider_raw_response: str
    provider_split_normalized_ohlcv: str
    provider_split_normalized_allowed_uses: tuple[str, ...]
    provider_split_normalized_forbidden_uses: tuple[str, ...]
    as_traded_close: str
    as_traded_close_allowed_uses: tuple[str, ...]
    as_traded_close_forbidden_uses: tuple[str, ...]
    source_ohlc: str
    distribution_inputs: tuple[str, ...]
    accumulation: str
    base_session: str
    base_value: str
    period_return_formula: str
    total_return_index_formula: str
    factor_formula: str
    adjusted_ohlc_formula: str
    terminal_or_tail_anchoring: str
    append_policy: str
    pre_base_backfill_policy: str

    @model_validator(mode="after")
    def validate_price_boundaries(self) -> CanonicalPricePolicy:
        if not (self.canonical_price == self.calculation_price == self.backtest_price):
            raise ValueError("Calculation and backtest must share the canonical price")
        if "evidence" not in self.provider_adjusted_close:
            raise ValueError("Provider adjusted close must remain evidence only")
        return self


class StorageRetentionPolicy(StrictModel):
    source_snapshot: str
    source_snapshot_retention: str
    qualified_import_snapshot: str
    qualified_import_retention: str
    canonical_dataset: str
    partition_assignment: str
    incremental_revision: str
    lineage_manifest: str
    postgresql: str
    product_owned_research_evidence: str
    product_model_state: str
    product_recommendation: str
    product_transient_computation: str
    product_retirement: str
    obsolete_unreferenced_revision: str
    provider_adjusted_close: str


class MissingReasonPolicy(StrictModel):
    codes: tuple[str, ...] = Field(min_length=1)
    value_rule: str
    out_of_scope_rule: str


class ArtifactIdentityBoundaryPolicy(StrictModel):
    semantic_hash_rule: Literal["identity_hash_and_semantic_payload_use_identical_fields"]
    content_identity_rule: Literal["content_hash_is_not_semantic_identity"]
    dataset_revision_identity_authority: Literal["data_contracts"]
    factor_materialization_identity_authority: Literal["factors"]
    research_runtime_identity_authority: Literal["research_methods"]
    product_runtime_identity_authority: Literal["products"]
    foreign_identity_rule: Literal[
        "dataset_rows_reference_declared_foreign_identities_without_redefining_their_semantic_hashes"
    ]


class DataFieldContract(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    data_type: str = Field(pattern=r"^[a-z][a-z0-9_]*(?:\[[a-z0-9_, ]+\])?$")
    nullable: bool
    description: str


class SourceSnapshotContract(StrictModel):
    key: str
    storage: str
    primary_key: tuple[str, ...] = Field(min_length=1)
    payload_policy: str
    field_roles: dict[str, str] = Field(min_length=1)
    fields: list[DataFieldContract] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_fields(self) -> SourceSnapshotContract:
        _validate_fields(self.fields, primary_key=self.primary_key)
        names = _field_names_from_fields(self.fields)
        if not set(self.field_roles.values()).issubset(names):
            raise ValueError("Source snapshot role references an unknown field")
        if len(self.field_roles.values()) != len(set(self.field_roles.values())):
            raise ValueError("Source snapshot roles must reference distinct fields")
        return self


class QualifiedImportContract(StrictModel):
    """Evidence envelope for a reviewed legacy/manual dataset import.

    A qualified import is deliberately separate from ``source_snapshot``: its
    payload is an exact export from a reviewed source system, not an exact
    provider HTTP response.  Keeping the two envelopes distinct prevents a
    migrated research history from acquiring a false provider/PIT claim.
    """

    key: str
    storage: str
    primary_key: tuple[str, ...] = Field(min_length=1)
    payload_policy: str
    field_roles: dict[str, str] = Field(min_length=1)
    fields: list[DataFieldContract] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_fields(self) -> QualifiedImportContract:
        _validate_fields(self.fields, primary_key=self.primary_key)
        names = _field_names_from_fields(self.fields)
        if not set(self.field_roles.values()).issubset(names):
            raise ValueError("Qualified import role references an unknown field")
        if len(self.field_roles.values()) != len(set(self.field_roles.values())):
            raise ValueError("Qualified import roles must reference distinct fields")
        if self.payload_policy == "exact_provider_response_bytes":
            raise ValueError("Qualified imports cannot masquerade as provider responses")
        return self


class DataCategoryContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    description: str
    subject_identity: str
    temporal_axes: tuple[str, ...] = Field(min_length=1)
    required_quality_dimensions: tuple[str, ...] = Field(min_length=1)


class DailyOhlcvQualityPolicy(StrictModel):
    applies_to_category: str
    admission_statuses: tuple[Literal["passed"], Literal["blocked"]]
    warning_activation: Literal["forbidden"]
    threshold_resolution: str
    common_checks: dict[str, tuple[str, ...]]
    profile_checks: dict[UsageProfile, dict[str, tuple[str, ...]]]

    @model_validator(mode="after")
    def validate_checks(self) -> DailyOhlcvQualityPolicy:
        if not self.common_checks or any(not checks for checks in self.common_checks.values()):
            raise ValueError("Daily OHLCV common quality groups cannot be empty")
        if set(self.profile_checks) != {"research_backtest", "production_current"}:
            raise ValueError("Daily OHLCV profile quality gates are incomplete")
        for profile, groups in self.profile_checks.items():
            if not groups or any(not checks for checks in groups.values()):
                raise ValueError(f"Daily OHLCV {profile} quality groups cannot be empty")
        return self


class DatasetContract(StrictModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    data_category: str
    allowed_usage_profiles: tuple[UsageProfile, ...] = Field(min_length=1)
    domain: str
    subject_identity: str
    grain: str
    time_axis: str
    availability_axis: str | None
    availability_class: str
    primary_key: tuple[str, ...] = Field(min_length=1)
    source_series: tuple[str, ...]
    cleaning: tuple[str, ...]
    storage: str
    input_datasets: tuple[str, ...]
    fields: list[DataFieldContract] = Field(min_length=1)
    row_constraints: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_fields(self) -> DatasetContract:
        _validate_fields(self.fields, primary_key=self.primary_key)
        _unique("usage profile", list(self.allowed_usage_profiles))
        names = _field_names_from_fields(self.fields)
        if self.subject_identity not in names:
            raise ValueError(f"Dataset {self.key} omits its subject identity")
        if self.time_axis not in names:
            raise ValueError(f"Dataset {self.key} omits its time axis")
        if self.availability_axis is not None and self.availability_axis not in names:
            raise ValueError(f"Dataset {self.key} omits its availability axis")
        if "provider_adj_close_evidence" in names:
            raise ValueError("Provider adjusted close is forbidden in canonical datasets")
        if self.domain != self.key:
            raise ValueError("Dataset key and domain must be identical in v0.24")
        return self


class DataContractsCatalog(StrictModel):
    framework_inputs: FrameworkInputPolicy | FactorOwnedInputPolicy | None = None
    schema_version: Literal[
        "v0.24.data_contracts.v4",
        "v0.25.data_contracts.v1",
        "v0.26.data_contracts.v1",
        "v0.30.data_contracts.v1",
    ]
    contract_kind: Literal["data_contracts"]
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    contract_scope_policy: ContractScopePolicy
    usage_profiles: list[DataUsageProfileContract] = Field(min_length=2)
    dataset_revision_envelope_policy: DatasetRevisionEnvelopePolicy
    subject_identity_policy: SubjectIdentityPolicy
    canonical_price_policy: CanonicalPricePolicy
    storage_retention_policy: StorageRetentionPolicy
    missing_reason_policy: MissingReasonPolicy
    artifact_identity_boundary_policy: ArtifactIdentityBoundaryPolicy
    source_snapshot_schema: SourceSnapshotContract
    qualified_import_schema: QualifiedImportContract
    data_categories: list[DataCategoryContract] = Field(min_length=1)
    daily_ohlcv_quality_policy: DailyOhlcvQualityPolicy
    providers: list[ProviderContract] = Field(min_length=1)
    series: list[SeriesContract] = Field(min_length=1)
    cleaning: list[CleaningContract] = Field(default_factory=list)
    datasets: list[DatasetContract] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def reject_inventory_descriptions(cls, data: Any) -> Any:
        if isinstance(data, dict):
            forbidden = {
                "asset_count",
                "member_count",
                "security_count",
                "symbols",
                "members",
                "coverage_start",
                "coverage_end",
            }
            if forbidden & set(data):
                raise ValueError("Data contract cannot describe the current inventory")
        return data

    @model_validator(mode="after")
    def validate_references(self) -> DataContractsCatalog:
        major, minor, _patch = self.contract_version.split(".")
        expected = f"this_catalog_is_the_only_v{major}.{minor}_data_contract_authority"
        if self.contract_scope_policy.authority != expected:
            raise ValueError("Data authority differs from its contract version")
        _unique("usage profile key", [item.key for item in self.usage_profiles])
        if {item.key for item in self.usage_profiles} != {
            "research_backtest",
            "production_current",
        }:
            raise ValueError("Both data usage profiles are required")
        _unique("category key", [item.key for item in self.data_categories])
        _unique("provider key", [item.key for item in self.providers])
        _unique("series key", [item.key for item in self.series])
        _unique("cleaning key", [item.key for item in self.cleaning])
        _unique("dataset key", [item.key for item in self.datasets])

        providers = {item.key for item in self.providers}
        if any(item.version.provider not in providers for item in self.series):
            raise ValueError("Data series references an unknown provider")
        referenced_providers = {item.version.provider for item in self.series}
        if referenced_providers != providers:
            raise ValueError("Data contract contains an unreferenced provider")
        for item in self.series:
            for source_field, target_field in item.version.field_mapping.items():
                normalized_source = source_field.lower().replace(" ", "")
                if "adjclose" in normalized_source and target_field != (
                    "provider_adj_close_evidence"
                ):
                    raise ValueError(
                        f"Data series {item.key} treats provider Adj Close as canonical data"
                    )

        series = {item.key for item in self.series}
        cleaning = {item.key for item in self.cleaning}
        categories = {item.key: item for item in self.data_categories}
        if self.daily_ohlcv_quality_policy.applies_to_category not in categories:
            raise ValueError("Daily OHLCV quality policy references an unknown category")
        datasets = {item.key: item for item in self.datasets}
        referenced_series: set[str] = set()
        referenced_cleaning: set[str] = set()
        referenced_categories: set[str] = set()
        for dataset in self.datasets:
            referenced_series.update(dataset.source_series)
            referenced_cleaning.update(dataset.cleaning)
            referenced_categories.add(dataset.data_category)
            category = categories.get(dataset.data_category)
            if category is None:
                raise ValueError(f"Dataset {dataset.key} references an unknown data category")
            if dataset.subject_identity != category.subject_identity:
                raise ValueError(
                    f"Dataset {dataset.key} conflicts with its category subject identity"
                )
            if dataset.time_axis not in category.temporal_axes:
                raise ValueError(f"Dataset {dataset.key} conflicts with category time axes")
            if not set(dataset.source_series).issubset(series):
                raise ValueError(f"Dataset {dataset.key} references an unknown series")
            if not set(dataset.cleaning).issubset(cleaning):
                raise ValueError(f"Dataset {dataset.key} references unknown cleaning")
            if not set(dataset.input_datasets).issubset(datasets):
                raise ValueError(f"Dataset {dataset.key} references an unknown input dataset")
        if referenced_series != series:
            raise ValueError("Data contract contains an unreferenced Series")
        if referenced_cleaning != cleaning:
            raise ValueError("Data contract contains an unreferenced Cleaning method")
        if referenced_categories != set(categories):
            raise ValueError("Data contract contains an unreferenced Data Category")
        expected_subjects = {
            "market_daily_bar": self.subject_identity_policy.market_bar,
            "reference_market_daily": self.subject_identity_policy.reference_series,
            "reference_rate_observation": self.subject_identity_policy.reference_series,
            "calendar_session": self.subject_identity_policy.calendar_session,
            "factor_value_daily": self.subject_identity_policy.downstream_security_output,
            "signal_value_daily": self.subject_identity_policy.downstream_security_output,
            "model_training_batch": self.subject_identity_policy.downstream_security_output,
            "model_score_daily": self.subject_identity_policy.downstream_security_output,
            "strategy_target": self.subject_identity_policy.downstream_security_output,
        }
        for dataset_key, subject_identity in expected_subjects.items():
            if datasets[dataset_key].subject_identity != subject_identity:
                raise ValueError(
                    f"Dataset {dataset_key} conflicts with the subject identity policy"
                )
        _validate_acyclic_dataset_inputs(self.datasets)
        for dataset in self.datasets:
            for input_key in dataset.input_datasets:
                input_profiles = set(datasets[input_key].allowed_usage_profiles)
                if not set(dataset.allowed_usage_profiles) <= input_profiles:
                    raise ValueError(
                        f"Dataset {dataset.key} crosses an incompatible usage-profile boundary"
                    )
        return self


def _field_names_from_fields(fields: list[DataFieldContract]) -> set[str]:
    return {item.name for item in fields}


def _validate_acyclic_dataset_inputs(datasets: list[DatasetContract]) -> None:
    dependencies = {item.key: set(item.input_datasets) for item in datasets}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            raise ValueError("Dataset input graph contains a cycle")
        if key in visited:
            return
        visiting.add(key)
        for dependency in dependencies[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for dataset_key in dependencies:
        visit(dataset_key)


def _unique(label: str, values: list[str]) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate {label}")


def _validate_fields(fields: list[DataFieldContract], *, primary_key: tuple[str, ...]) -> None:
    _unique("field name", [item.name for item in fields])
    by_name = {item.name: item for item in fields}
    if not set(primary_key).issubset(by_name):
        raise ValueError("Primary-key fields are missing from the schema")
    if any(by_name[name].nullable for name in primary_key):
        raise ValueError("Primary-key fields must be non-nullable")
