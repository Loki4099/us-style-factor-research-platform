from __future__ import annotations

from collections import Counter
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.catalog.framework_contract import FactorOwnedInputPolicy, FrameworkInputPolicy
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.catalog_contract import FactorCatalogContract

type ExpressionAxis = Literal[
    "security_panel",
    "reference_series",
    "cross_section_context",
    "scalar",
]
type AssetType = Literal["stock", "adr", "etf", "etp", "global_context"]
type TradableAssetType = Literal["stock", "adr", "etf", "etp"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExpressionNode(StrictModel):
    """Portable typed AST node; execution semantics live in the operator registry."""

    op: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    args: tuple[ExpressionNode, ...] = ()
    params: dict[str, Any] = Field(default_factory=dict)
    dtype: Literal["float64", "decimal_q18", "boolean", "event"]
    axis: ExpressionAxis
    unit: str = Field(min_length=1)


class OperatorSpec(StrictModel):
    operator_key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    semantic_version: int = Field(ge=1)
    category: Literal[
        "source",
        "arithmetic",
        "boolean",
        "rolling",
        "regression",
        "calendar",
        "cross_sectional",
        "reference",
        "corporate_action",
    ]
    min_args: int = Field(ge=0)
    max_args: int | None = Field(default=None, ge=0)
    window_direction: Literal["none", "past_including_current", "past_excluding_current"]
    default_min_periods: int | Literal["window", "operator_specific"] | None
    missing_policy: str = Field(min_length=1)
    tie_policy: str | None = None
    required_params: tuple[str, ...] = ()
    optional_params: tuple[str, ...] = ()
    numeric_notes: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_arity(self) -> Self:
        if self.max_args is not None and self.max_args < self.min_args:
            raise ValueError("max_args must be greater than or equal to min_args")
        _require_unique(f"required parameter for {self.operator_key}", self.required_params)
        _require_unique(f"optional parameter for {self.operator_key}", self.optional_params)
        overlap = set(self.required_params).intersection(self.optional_params)
        if overlap:
            raise ValueError(
                f"operator {self.operator_key} has required/optional parameter overlap: "
                f"{sorted(overlap)}"
            )
        return self


class HistoryContract(StrictModel):
    required_history_sessions: int = Field(ge=0)
    required_calendar_history: str | None = None
    calculation_history_sessions: int | None = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )

    @property
    def input_history_sessions(self) -> int:
        return max(self.required_history_sessions, self.calculation_history_sessions or 0)


class DefinitionStatus(StrictModel):
    definition_status: Literal["active"] = "active"
    computability_status: Literal["materializable"] = "materializable"
    research_status: Literal[
        "canonical",
        "research_tier",
        "research_benchmark",
        "conditional_hypothesis",
        "legacy_control",
        "exploratory",
        "unverified",
    ]


class FactorDefinition(StrictModel):
    definition_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1)
    namespace: Literal["core", "qlib_alpha158_no_vwap_v0_9_7", "xs", "context"]
    family_key: str = Field(min_length=1)
    stage: Literal[2]
    entity_axis: Literal["security_panel", "reference_series", "cross_section_context"]
    numeric_contract: Literal["decimal_q18", "nullable_float64"]
    applicable_asset_types: tuple[AssetType, ...]
    raw_expression: ExpressionNode
    score_transform: ExpressionNode | None = None
    stored_terminal: Literal["raw", "score"] = "raw"
    direction: Literal["neutral", "higher", "lower"] = "neutral"
    known_at: Literal["session_close", "reference_publication_close"]
    history: HistoryContract
    status: DefinitionStatus
    evidence_source: tuple[str, ...]
    source_formula: str = Field(min_length=1)
    source_identity: str = Field(pattern=r"^[A-Za-z0-9_.@+:-]+$")
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    value_equivalence: Literal[
        "exact", "signed", "monotonic", "rank_equivalent", "related_only", "none"
    ] = "none"

    @model_validator(mode="after")
    def validate_axis_and_assets(self) -> Self:
        is_context = self.namespace == "context"
        if is_context != ("global_context" in self.applicable_asset_types):
            raise ValueError("Only Context definitions may use global_context")
        if self.raw_expression.axis != self.entity_axis:
            raise ValueError("raw expression axis must match definition entity axis")
        if not is_context and self.entity_axis != "security_panel":
            raise ValueError("Tradable Factor definitions must use the Security panel")
        return self


class ProvenanceSource(StrictModel):
    provenance_id: str = Field(pattern=r"^[A-Za-z0-9_.@+:-]+$")
    title: str = Field(min_length=1)
    version: str = Field(min_length=1)
    revision: str | None = None
    upstream_url: str | None = None
    role: Literal["formula_specification", "numeric_oracle", "research_evidence"]


class DerivedInputSpec(StrictModel):
    derived_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    formula: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    expression: ExpressionNode
    derivation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_fingerprint(self) -> Self:
        observed = derived_input_fingerprint(self)
        if self.derivation_fingerprint != observed:
            raise ValueError(f"derived input fingerprint differs: {self.derived_key}")
        return self


class FactorInputBinding(StrictModel):
    """One formula-visible input bound to one governed data-contract field."""

    input_key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.]*$")
    dataset_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    dataset_role: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    field_name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    subject_security_key: str | None = Field(default=None, min_length=1)
    dataset_subject_key: str | None = Field(default=None, min_length=1)
    subject_resolution: str = Field(min_length=1)
    availability_rule: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_subject_selector(self) -> Self:
        selectors = sum(
            value is not None for value in (self.subject_security_key, self.dataset_subject_key)
        )
        environment_resolved = self.subject_resolution == (
            "registered_market_execution_environment_benchmark_resolved_to_security_sid"
        )
        if self.dataset_role == "valuation_market" or environment_resolved:
            if selectors:
                raise ValueError(
                    "Panel or environment-resolved Factor input cannot select a fixed subject"
                )
        elif selectors != 1:
            raise ValueError("Reference Factor input must select exactly one subject")
        return self


class ResearchInputContract(StrictModel):
    subject_identity: Literal["security_sid"] = "security_sid"
    panel_axis: Literal["security_panel"] = "security_panel"
    row_key: tuple[str, ...]
    asset_pool_admission_rule: str = Field(min_length=1)
    required_asset_pool_lineage: tuple[str, ...] = Field(min_length=1)
    input_bindings: tuple[FactorInputBinding, ...] = Field(min_length=1)
    score_transform_field_keys: tuple[str, ...] = ("raw_factor_value",)
    derived_inputs: tuple[DerivedInputSpec, ...]

    @property
    def canonical_field_keys(self) -> tuple[str, ...]:
        """Formula keys are derived from bindings; they are not a second contract list."""

        return tuple(item.input_key for item in self.input_bindings)

    @model_validator(mode="after")
    def validate_inputs(self) -> Self:
        if self.row_key != ("security_sid", "session_date"):
            raise ValueError("Factor research rows must be keyed by Security SID and session")
        _require_unique("Factor input key", self.canonical_field_keys)
        _require_unique("score-transform field key", self.score_transform_field_keys)
        _require_unique("derived input key", (item.derived_key for item in self.derived_inputs))
        overlap = set(self.canonical_field_keys).intersection(self.score_transform_field_keys)
        if overlap:
            raise ValueError(f"canonical and score-transform fields overlap: {sorted(overlap)}")
        return self


class FactorGovernance(StrictModel):
    authority: str = Field(
        pattern=r"^this_registry_is_the_only_v[0-9]+\.[0-9]+_factor_contract_authority$"
    )
    contract_role: Literal["formula_operator_input_history_pack_and_materialization_contract"]
    formula_usage: Literal["usage_profile_neutral"]
    data_availability_claims: Literal["forbidden"]
    definition_counts: Literal["derived_not_attested"]
    decision_frequency_dependency: Literal["forbidden"]


class FactorMaterializationContract(StrictModel):
    usage_profiles: tuple[Literal["research_backtest", "production_current"], ...]
    input_admission: str = Field(min_length=1)
    output_datasets_by_axis: dict[
        Literal["security_panel", "reference_series", "cross_section_context"], str
    ]
    history_resolution: str = Field(min_length=1)
    gap_policy: str = Field(min_length=1)
    execution_grid: Literal["daily_completed_sessions"]
    decision_frequency_dependency: Literal["forbidden"]
    context_storage_rule: str = Field(min_length=1)
    persistence_unit: Literal["one_factor_definition_series_per_revision"]
    request_scope_role: Literal["compute_and_read_plan_only_not_series_or_revision_identity"]
    definition_semantic_fingerprint_rule: str = Field(min_length=1)
    dependency_closure_rule: str = Field(min_length=1)
    registry_fingerprint_role: Literal["release_lineage_only"]
    coverage_request_role: Literal["minimum_required_coverage_not_series_identity"]
    series_identity_fields: tuple[str, ...] = Field(min_length=1)
    revision_content_fields: tuple[str, ...] = Field(min_length=1)
    long_term_storage: Literal["partitioned_columnar_dataset_revision"]
    partitioning_policy: str = Field(min_length=1)
    incremental_update: str = Field(min_length=1)
    publication_rule: str = Field(min_length=1)
    profile_refresh_rules: dict[Literal["research_backtest", "production_current"], str]
    row_contract_authority: str = Field(min_length=1)
    quality_rule: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_materialization(self) -> Self:
        if self.usage_profiles != ("research_backtest", "production_current"):
            raise ValueError("Factor materialization must support both usage profiles")
        if self.output_datasets_by_axis != {
            "security_panel": "factor_value_daily",
            "reference_series": "factor_context_value_daily",
            "cross_section_context": "factor_context_value_daily",
        }:
            raise ValueError("Factor axes must bind to the two canonical output datasets")
        expected_series_identity = (
            "usage_profile",
            "universe_definition_id",
            "factor_definition_id",
            "factor_definition_semantic_fingerprint",
        )
        if self.series_identity_fields != expected_series_identity:
            raise ValueError("Factor Series identity fields differ from the canonical set")
        expected_revision_content = (
            "factor_series_id",
            "parent_factor_series_revision_id",
            "asset_pool_revision_id",
            "data_binding_set_id",
            "quality_gate_id",
            "exact_dependency_dataset_revision_ids",
            "coverage_start",
            "coverage_end",
            "partition_payload_hashes",
            "lineage_fingerprint",
        )
        if self.revision_content_fields != expected_revision_content:
            raise ValueError("Factor Series revision content fields differ from the canonical set")
        forbidden_identity_fields = {
            "frequency",
            "factor_registry_fingerprint",
            "selected_definition_ids",
            "selected_definition_ids_and_expression_fingerprints",
            "feature_pack_key",
            "materialization_session_range",
            "maximum_relative_history_requirement",
        }
        observed_forbidden = forbidden_identity_fields.intersection(self.series_identity_fields)
        if observed_forbidden:
            raise ValueError(
                "Request, release-global or decision fields cannot identify a Factor Series: "
                f"{sorted(observed_forbidden)}"
            )
        if set(self.profile_refresh_rules) != {
            "research_backtest",
            "production_current",
        }:
            raise ValueError("Factor refresh rules must cover both usage profiles")
        return self


class FeaturePack(StrictModel):
    pack_key: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    applicable_asset_types: tuple[TradableAssetType, ...]
    ordered_definition_ids: tuple[str, ...] = Field(min_length=1)
    pack_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class FactorRegistry(StrictModel):
    catalog: FactorCatalogContract | None = Field(default=None, exclude_if=lambda v: v is None)
    framework_inputs: FrameworkInputPolicy | FactorOwnedInputPolicy | None = None
    schema_version: Literal[
        "v0.24.factor_registry.v4",
        "v0.25.factor_registry.v1",
        "v0.26.factor_registry.v1",
        "v0.30.factor_registry.v1",
    ]
    contract_kind: Literal["factors"]
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    status: Literal["active"]
    governance: FactorGovernance
    input_contract: ResearchInputContract
    materialization_contract: FactorMaterializationContract
    provenance_sources: tuple[ProvenanceSource, ...]
    operator_registry: tuple[OperatorSpec, ...]
    definitions: tuple[FactorDefinition, ...]
    feature_packs: tuple[FeaturePack, ...]

    @property
    def fingerprint(self) -> str:
        """Semantic registry fingerprint; the release manifest separately binds bytes."""

        return sha256_hexdigest(self.model_dump(mode="json"))

    @model_validator(mode="after")
    def validate_registry(self) -> Self:
        if (self.schema_version in {"v0.26.factor_registry.v1", "v0.30.factor_registry.v1"}) != (
            self.catalog is not None
        ):
            raise ValueError("factor_catalog_schema_generation_mismatch")
        if self.catalog is not None:
            definitions = {d.definition_id: d for d in self.definitions}
            entries = {e.factor_id: e for e in self.catalog.entries}
            if not definitions.keys() <= entries.keys():
                raise ValueError("factor_catalog_definition_coverage_incomplete")
            for entry in entries.values():
                definition = definitions.get(entry.formula_definition_id)
                if definition is None:
                    raise ValueError("factor_catalog_unknown_formula")
                if (
                    entry.factor_id in definitions
                    and entry.factor_id != entry.formula_definition_id
                ):
                    raise ValueError("factor_catalog_cannot_relabel_existing_formula")
                fields = {
                    str(n.params["field_key"])
                    for n in walk_expression(definition.raw_expression)
                    if n.op == "Field"
                }
                if {i.field_key for i in entry.inputs} != fields:
                    raise ValueError("factor_catalog_input_closure_mismatch")
                bindings = {b.input_key: b for b in self.input_contract.input_bindings}
                for dependency in entry.inputs:
                    binding = bindings.get(dependency.field_key)
                    if binding is None:
                        raise ValueError("factor_catalog_unknown_input_field")
                    if binding.subject_security_key is not None and (
                        dependency.binding != "fixed_security"
                        or dependency.subject_key != binding.subject_security_key
                    ):
                        raise ValueError("factor_catalog_fixed_reference_differs")
                    if binding.dataset_subject_key is not None and (
                        dependency.binding != "fixed_series"
                        or dependency.subject_key != binding.dataset_subject_key
                    ):
                        raise ValueError("factor_catalog_fixed_series_differs")
                if entry.output == "analysis_assets" and definition.entity_axis != "security_panel":
                    raise ValueError("factor_catalog_formula_output_mismatch")
        major, minor, _patch = self.contract_version.split(".")
        expected_authority = f"this_registry_is_the_only_v{major}.{minor}_factor_contract_authority"
        if self.governance.authority != expected_authority:
            raise ValueError("Factor authority differs from its declared contract version")
        definition_ids = tuple(item.definition_id for item in self.definitions)
        _require_unique("definition ID", definition_ids)
        operator_keys = tuple(item.operator_key for item in self.operator_registry)
        _require_unique("operator key", operator_keys)
        provenance_ids = tuple(item.provenance_id for item in self.provenance_sources)
        _require_unique("provenance ID", provenance_ids)
        _require_unique("feature-pack key", (item.pack_key for item in self.feature_packs))

        operators = {item.operator_key: item for item in self.operator_registry}
        known_provenance = set(provenance_ids)
        referenced_provenance: set[str] = set()
        canonical_fields = set(self.input_contract.canonical_field_keys)
        score_fields = set(self.input_contract.score_transform_field_keys)
        for definition in self.definitions:
            referenced_provenance.add(definition.source_identity)
            referenced_provenance.update(definition.evidence_source)
            if definition.source_identity not in known_provenance:
                raise ValueError(
                    f"unknown formula provenance for {definition.definition_id}: "
                    f"{definition.source_identity}"
                )
            unknown_evidence = set(definition.evidence_source).difference(known_provenance)
            if unknown_evidence:
                raise ValueError(
                    f"unknown evidence provenance for {definition.definition_id}: "
                    f"{sorted(unknown_evidence)}"
                )
            _validate_expression(
                definition.raw_expression,
                operators=operators,
                allowed_fields=canonical_fields,
                definition_id=definition.definition_id,
            )
            if definition.score_transform is not None:
                _validate_expression(
                    definition.score_transform,
                    operators=operators,
                    allowed_fields=canonical_fields | score_fields,
                    definition_id=definition.definition_id,
                )
            observed = factor_expression_fingerprint(definition, operators)
            if definition.expression_fingerprint != observed:
                raise ValueError(f"expression fingerprint differs: {definition.definition_id}")

        for derivation in self.input_contract.derived_inputs:
            _validate_expression(
                derivation.expression,
                operators=operators,
                allowed_fields=canonical_fields,
                definition_id=f"derived:{derivation.derived_key}",
            )
            if not any(
                node == derivation.expression
                for definition in self.definitions
                for root in (
                    definition.raw_expression,
                    *((definition.score_transform,) if definition.score_transform else ()),
                )
                for node in walk_expression(root)
            ):
                raise ValueError(f"unreferenced derived input: {derivation.derived_key}")

        if referenced_provenance != known_provenance:
            raise ValueError(
                "unreferenced provenance source: "
                f"{sorted(known_provenance - referenced_provenance)}"
            )

        known_definitions = set(definition_ids)
        for pack in self.feature_packs:
            _require_unique(f"definition in pack {pack.pack_key}", pack.ordered_definition_ids)
            unknown = set(pack.ordered_definition_ids).difference(known_definitions)
            if unknown:
                raise ValueError(
                    f"feature pack {pack.pack_key} references unknown definitions: "
                    f"{sorted(unknown)}"
                )
            if pack.pack_fingerprint != feature_pack_fingerprint(pack):
                raise ValueError(f"feature pack fingerprint differs: {pack.pack_key}")

        packed_definitions = {
            definition_id
            for pack in self.feature_packs
            for definition_id in pack.ordered_definition_ids
        }
        if packed_definitions != known_definitions:
            raise ValueError(
                f"unreferenced Factor definition: {sorted(known_definitions - packed_definitions)}"
            )

        return self


def factor_expression_fingerprint(
    definition: FactorDefinition,
    operators: dict[str, OperatorSpec],
) -> str:
    roots: tuple[ExpressionNode, ...] = (definition.raw_expression,)
    if definition.score_transform is not None:
        roots += (definition.score_transform,)
    versions = {
        node.op: operators[node.op].semantic_version
        for root in roots
        for node in walk_expression(root)
    }
    return sha256_hexdigest(
        {
            "contract": "v0.24.typed_expression.v1",
            "raw_expression": definition.raw_expression.model_dump(mode="json"),
            "score_transform": (
                definition.score_transform.model_dump(mode="json")
                if definition.score_transform is not None
                else None
            ),
            "operator_semantic_versions": versions,
            "numeric_contract": definition.numeric_contract,
            "known_at": definition.known_at,
        }
    )


def derived_input_fingerprint(spec: DerivedInputSpec) -> str:
    return sha256_hexdigest(
        {
            "contract": "v0.24.factor_input_derivation.v1",
            "derived_key": spec.derived_key,
            "formula": spec.formula,
            "purpose": spec.purpose,
            "expression": spec.expression.model_dump(mode="json"),
        }
    )


def feature_pack_fingerprint(pack: FeaturePack) -> str:
    return sha256_hexdigest(
        {
            "pack_key": pack.pack_key,
            "ordered_definition_ids": pack.ordered_definition_ids,
            "applicable_asset_types": pack.applicable_asset_types,
        }
    )


def walk_expression(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
    return (node, *(child for arg in node.args for child in walk_expression(arg)))


def _validate_expression(
    root: ExpressionNode,
    *,
    operators: dict[str, OperatorSpec],
    allowed_fields: set[str],
    definition_id: str,
) -> None:
    for node in walk_expression(root):
        try:
            spec = operators[node.op]
        except KeyError as error:
            raise ValueError(f"unknown operator {node.op} in {definition_id}") from error
        arity = len(node.args)
        if arity < spec.min_args or (spec.max_args is not None and arity > spec.max_args):
            raise ValueError(f"invalid arity for {node.op} in {definition_id}: received {arity}")
        parameter_keys = set(node.params)
        required_params = set(spec.required_params)
        allowed_params = required_params | set(spec.optional_params)
        missing_params = required_params - parameter_keys
        unknown_params = parameter_keys - allowed_params
        if missing_params:
            raise ValueError(
                f"missing parameters for {node.op} in {definition_id}: {sorted(missing_params)}"
            )
        if unknown_params:
            raise ValueError(
                f"unknown parameters for {node.op} in {definition_id}: {sorted(unknown_params)}"
            )
        if node.op == "RollingMultivariateOLS":
            _validate_rolling_multivariate_ols_params(node, definition_id)
        if node.op == "Field":
            field_key = node.params.get("field_key")
            if field_key not in allowed_fields:
                raise ValueError(f"non-canonical Field key in {definition_id}: {field_key!r}")
        if node.axis == "security_panel" and "asset_id" in str(node.params):
            raise ValueError(f"legacy Asset identity appears in {definition_id}")


def _validate_rolling_multivariate_ols_params(node: ExpressionNode, definition_id: str) -> None:
    method = node.params.get("method")
    if method == "frazzini_pedersen_beta":
        required = {"method", "correlation_window", "volatility_window", "min_periods"}
        forbidden = {"window", "lags"}
    elif method is None:
        required = {"window", "lags", "min_periods"}
        forbidden = {"correlation_window", "volatility_window"}
    else:
        raise ValueError(f"unknown RollingMultivariateOLS method in {definition_id}: {method!r}")
    missing = required.difference(node.params)
    present_forbidden = forbidden.intersection(node.params)
    if missing or present_forbidden:
        raise ValueError(
            f"invalid RollingMultivariateOLS parameters in {definition_id}: "
            f"missing={sorted(missing)}, forbidden={sorted(present_forbidden)}"
        )


def _require_unique(label: str, values: Any) -> None:
    items = tuple(values)
    duplicates = sorted(key for key, count in Counter(items).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {label}s: {duplicates}")
