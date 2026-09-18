"""Factor-owned catalog metadata; no execution engine or active-release override."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from style_rotation.core.contract_types import StrictModel

Category = Literal[
    "price_geometry",
    "trend_momentum",
    "range_strength",
    "risk",
    "volume_liquidity",
    "relative_strength_breadth",
    "rates",
]


class CatalogLabel(StrictModel):
    zh: str = Field(min_length=1)
    en: str = Field(min_length=1)


class FactorOwnedInput(StrictModel):
    field_key: str
    binding: Literal[
        "analysis_assets",
        "environment_benchmark",
        "fixed_security",
        "fixed_series",
        "fixed_universe",
    ]
    subject_key: str | None = None

    @model_validator(mode="after")
    def validate_subject(self) -> FactorOwnedInput:
        fixed = self.binding.startswith("fixed_")
        if fixed != bool(self.subject_key):
            raise ValueError("factor_input_subject_binding_mismatch")
        return self


class FactorCatalogEntry(StrictModel):
    factor_id: str
    formula_definition_id: str
    name: CatalogLabel
    scope: Literal["asset_technical", "market_technical", "macro"]
    collection: Literal["classic", "qlib_alpha158", "macro"]
    category: Category
    visibility: Literal["selectable", "historical_only"]
    aliases: tuple[str, ...] = ()
    inputs: tuple[FactorOwnedInput, ...] = Field(min_length=1)
    output: Literal["analysis_assets", "market_series"]
    native_universe_key: str | None = None
    legacy_model_dimension: str = Field(min_length=1)
    # Fixed windows remain part of the formula ID, not arbitrary user expressions.
    parameter_policy: Literal["fixed_formula_variant"] = "fixed_formula_variant"

    @model_validator(mode="after")
    def validate_entry(self) -> FactorCatalogEntry:
        if len({i.field_key for i in self.inputs}) != len(self.inputs):
            raise ValueError("duplicate_factor_owned_input")
        if (self.scope == "asset_technical") != (self.output == "analysis_assets"):
            raise ValueError("factor_catalog_output_scope_mismatch")
        if self.scope == "macro" and (
            self.visibility != "historical_only" or self.collection != "macro"
        ):
            raise ValueError("macro_factors_are_historical_only_in_v026")
        if self.collection == "qlib_alpha158" and self.scope != "asset_technical":
            raise ValueError("qlib_requires_asset_scope")
        if self.output == "market_series" and any(
            i.binding in {"analysis_assets", "environment_benchmark"} for i in self.inputs
        ):
            raise ValueError("market_factor_requires_fixed_reference")
        if (self.output == "market_series") != bool(self.native_universe_key):
            raise ValueError("market_factor_requires_native_universe")
        return self


class FactorCatalogContract(StrictModel):
    schema_version: Literal["v0.26.factor_catalog.v1"]
    categories: dict[Category, CatalogLabel]
    collections: dict[str, CatalogLabel]
    qlib_disclosure: CatalogLabel
    input_policy: Literal["server_resolves_factor_owned_dependencies"]
    alignment_policy: Literal["native_calendar_then_available_at_decision_cutoff"]
    cache_identity: Literal["formula_subject_parameters_data_revision_and_time_policy"]
    model_group_policy: Literal["snapshot_dimensions_separate_from_display_categories"]
    entries: tuple[FactorCatalogEntry, ...]

    @model_validator(mode="after")
    def validate_entries(self) -> FactorCatalogContract:
        ids = [entry.factor_id for entry in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_catalog_factor_id")
        for entry in self.entries:
            if entry.category not in self.categories or entry.collection not in self.collections:
                raise ValueError("unknown_catalog_classification")
        return self
