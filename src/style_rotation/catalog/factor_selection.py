"""v0.26 source-free selection contract, reusing v0.25 strategy primitives."""

from __future__ import annotations

from decimal import Decimal
from itertools import product
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from style_rotation.catalog.strategy_framework import (
    ExecutionSelection,
    Frequency,
    InvestmentSelection,
    ModelSelection,
    TimingRule,
)
from style_rotation.core.contract_types import Key, StrictModel
from style_rotation.signal.views import SignalTransformStep


class OwnedFactorSelection(StrictModel):
    signal_key: Key
    factor_id: str = Field(min_length=1)
    transforms: tuple[SignalTransformStep, ...] = ()


class FactorSignalChain(StrictModel):
    factors: tuple[OwnedFactorSelection, ...] = Field(min_length=1, max_length=256)
    model: ModelSelection
    model_dimension_keys: tuple[str, ...] = ()
    dimension_policy: Literal["catalog_v026", "v025_snapshot"] = "catalog_v026"
    output: Literal["investment_security", "market_scalar", "equal_weight_analysis_assets"]

    @model_validator(mode="after")
    def validate_signals(self) -> FactorSignalChain:
        keys = [f.signal_key for f in self.factors]
        model_keys = self.model.ordered_signal_keys
        if len(set(keys)) != len(keys) or len(set(model_keys)) != len(model_keys):
            raise ValueError("duplicate_factor_signal")
        if set(keys) != set(model_keys):
            raise ValueError("model_inputs_must_reference_all_selected_signals")
        if self.model_dimension_keys and (
            self.model.family_key != "hierarchical_weighted_mean"
            or len(self.model_dimension_keys) != len(model_keys)
            or any(not key.strip() for key in self.model_dimension_keys)
        ):
            raise ValueError("model_dimension_snapshot_invalid")
        if self.dimension_policy == "v025_snapshot" and not self.model_dimension_keys:
            raise ValueError("legacy_dimensions_require_snapshot")
        return self


class FactorBranchBase(StrictModel):
    signals: FactorSignalChain
    frequencies: tuple[Frequency, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def validate_frequencies(self) -> FactorBranchBase:
        if len(set(self.frequencies)) != len(self.frequencies):
            raise ValueError("duplicate_frequencies")
        return self


class FactorCrossSectionalBranch(FactorBranchBase):
    framework: Literal["cross_sectional"]
    top_k: Annotated[StrictInt, Field(gt=0)]
    holding_buffer_rank: Annotated[StrictInt, Field(gt=0)] | None = None
    allocation: Literal["equal_weight_selected"]

    @model_validator(mode="after")
    def validate_ranking(self) -> FactorCrossSectionalBranch:
        if self.holding_buffer_rank is not None and self.holding_buffer_rank < self.top_k:
            raise ValueError("holding_buffer_must_be_at_least_top_k")
        if self.signals.output != "investment_security":
            raise ValueError("cross_sectional_requires_investment_security_scores")
        return self


class FactorTimingBranch(FactorBranchBase):
    framework: Literal["timing"]
    rule: TimingRule
    triggered_target_exposure_percent: Decimal = Field(ge=0, le=100, allow_inf_nan=False)
    neutral_target_exposure_percent: Literal[100]

    @model_validator(mode="after")
    def validate_output(self) -> FactorTimingBranch:
        if self.signals.output not in {"market_scalar", "equal_weight_analysis_assets"}:
            raise ValueError("timing_requires_portfolio_scalar")
        return self


class FactorExperimentSelection(StrictModel):
    schema_version: Literal["v0.26.framework_experiment.v1"]
    investment: InvestmentSelection
    branches: tuple[
        Annotated[
            FactorCrossSectionalBranch | FactorTimingBranch, Field(discriminator="framework")
        ],
        ...,
    ] = Field(min_length=1, max_length=2)
    execution: ExecutionSelection

    @model_validator(mode="after")
    def validate_branches(self) -> FactorExperimentSelection:
        if len({b.framework for b in self.branches}) != len(self.branches):
            raise ValueError("duplicate_frameworks")
        return self

    def frequency_pairs(self) -> tuple[tuple[Frequency | None, Frequency | None], ...]:
        order: tuple[Frequency, ...] = ("daily", "weekly", "monthly")
        choices: dict[str, tuple[Frequency | None, ...]] = {
            "cross_sectional": (None,),
            "timing": (None,),
        }
        for branch in self.branches:
            choices[branch.framework] = tuple(f for f in order if f in branch.frequencies)
        return tuple(product(choices["cross_sectional"], choices["timing"]))
