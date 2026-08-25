from __future__ import annotations

from collections import Counter
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExpressionNode(StrictModel):
    """Portable typed AST node; execution semantics live in the operator registry."""

    op: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    args: tuple[ExpressionNode, ...] = ()
    params: dict[str, Any] = Field(default_factory=dict)
    dtype: Literal["float64", "decimal_q18", "boolean", "event"]
    axis: Literal["asset_panel", "reference_series", "cross_section_context", "scalar"]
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
    numeric_notes: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_arity(self) -> Self:
        if self.max_args is not None and self.max_args < self.min_args:
            raise ValueError("max_args must be greater than or equal to min_args")
        return self


class HistoryContract(StrictModel):
    required_history_sessions: int = Field(ge=0)
    required_calendar_history: str | None = None
    earliest_materializable_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    available_on_2007_01_01: bool
    history_basis: str = Field(min_length=1)
    insufficient_history_policy: Literal["shift_common_effective_start"] = (
        "shift_common_effective_start"
    )


class DefinitionStatus(StrictModel):
    definition_status: Literal["active"] = "active"
    computability_status: Literal["materializable"] = "materializable"
    research_status: Literal[
        "canonical",
        "research_tier",
        "research_benchmark",
        "conditional_hypothesis",
        "legacy_control",
        "research_only",
        "unverified",
    ]
    deployment_status: Literal["research_only"] = "research_only"


class FactorDefinition(StrictModel):
    definition_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1)
    namespace: Literal["core", "qlib_alpha158_no_vwap_v0_9_7", "xs", "context"]
    family_key: str = Field(min_length=1)
    stage: Literal[2]
    entity_axis: Literal["asset_panel", "reference_series", "cross_section_context"]
    numeric_contract: Literal["decimal_q18", "nullable_float64"]
    applicable_asset_types: tuple[Literal["stock", "adr", "etf", "etp", "global_context"], ...]
    raw_expression: ExpressionNode
    score_transform: ExpressionNode | None = None
    stored_terminal: Literal["raw", "score"] = "raw"
    direction: Literal["neutral", "higher", "lower"] = "neutral"
    known_at: Literal["session_close", "reference_publication_close"]
    history: HistoryContract
    status: DefinitionStatus
    evidence_source: tuple[str, ...]
    source_formula: str = Field(min_length=1)
    source_identity: str = Field(min_length=1)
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
        return self


class LegacyMapping(StrictModel):
    old_id: str = Field(min_length=1)
    new_id: str | None = None
    relationship: Literal[
        "exact", "signed", "monotonic", "rank_equivalent", "related_only", "retired"
    ]
    note: str = Field(min_length=1)


class SourcePin(StrictModel):
    source_key: str
    version: str
    revision: str | None = None
    path_or_url: str


class CountAttestation(StrictModel):
    core_technical: int
    qlib_alpha158_no_vwap: int
    actually_tested_market_xs: int
    asset_factor_definitions: int
    market_context_definitions: int
    active_definitions: int


class FactorLibraryManifest(StrictModel):
    schema_version: Literal["v0.23.factor_library_manifest.v1"]
    catalog_version: Literal["0.23.0"]
    status: Literal["wp0_frozen"]
    source_pins: tuple[SourcePin, ...]
    operator_registry: tuple[OperatorSpec, ...]
    definitions: tuple[FactorDefinition, ...]
    legacy_mappings: tuple[LegacyMapping, ...]
    count_attestation: CountAttestation

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        ids = [item.definition_id for item in self.definitions]
        duplicate_ids = [key for key, count in Counter(ids).items() if count > 1]
        if duplicate_ids:
            raise ValueError(f"duplicate definition IDs: {duplicate_ids}")
        operators = [item.operator_key for item in self.operator_registry]
        duplicate_operators = [key for key, count in Counter(operators).items() if count > 1]
        if duplicate_operators:
            raise ValueError(f"duplicate operators: {duplicate_operators}")
        known_operators = set(operators)
        operator_specs = {item.operator_key: item for item in self.operator_registry}
        unknown = sorted(
            {
                node.op
                for definition in self.definitions
                for node in _walk(definition.raw_expression)
                if node.op not in known_operators
            }
            | {
                node.op
                for definition in self.definitions
                if definition.score_transform is not None
                for node in _walk(definition.score_transform)
                if node.op not in known_operators
            }
        )
        if unknown:
            raise ValueError(f"unknown operators: {unknown}")
        for definition in self.definitions:
            roots: tuple[ExpressionNode, ...] = (definition.raw_expression,)
            if definition.score_transform is not None:
                roots += (definition.score_transform,)
            for root in roots:
                for node in _walk(root):
                    spec = operator_specs[node.op]
                    arity = len(node.args)
                    if arity < spec.min_args or (
                        spec.max_args is not None and arity > spec.max_args
                    ):
                        raise ValueError(
                            f"invalid arity for {node.op} in {definition.definition_id}: "
                            f"received {arity}"
                        )
        counts = Counter(item.namespace for item in self.definitions)
        expected = self.count_attestation
        if counts["core"] != expected.core_technical:
            raise ValueError("core count mismatch")
        if counts["qlib_alpha158_no_vwap_v0_9_7"] != expected.qlib_alpha158_no_vwap:
            raise ValueError("Qlib count mismatch")
        if counts["xs"] != expected.actually_tested_market_xs:
            raise ValueError("XS count mismatch")
        if counts["context"] != expected.market_context_definitions:
            raise ValueError("Context count mismatch")
        asset_count = len(self.definitions) - counts["context"]
        if asset_count != expected.asset_factor_definitions:
            raise ValueError("asset factor count mismatch")
        if len(self.definitions) != expected.active_definitions:
            raise ValueError("active definition count mismatch")
        return self


def _walk(node: ExpressionNode) -> tuple[ExpressionNode, ...]:
    return (node, *(child for arg in node.args for child in _walk(arg)))
