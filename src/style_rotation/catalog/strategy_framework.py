"""Typed v0.25 framework contract; activation follows the whole-release migration.

This module validates explicit research choices. It does not resolve live data,
register an alternate release, or provide a second execution engine.
"""

from __future__ import annotations

from decimal import Decimal
from itertools import product
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from style_rotation.core.contract_types import Key, StrictModel
from style_rotation.signal.views import SignalTransformStep

Frequency = Literal["daily", "weekly", "monthly"]
Framework = Literal["cross_sectional", "timing"]
NonEmpty = Annotated[str, Field(min_length=1)]


def _unique(values: tuple[str, ...], scope: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate_{scope}")


class SubjectSelection(StrictModel):
    mode: Literal["all_pool", "subset"]
    subject_keys: tuple[NonEmpty, ...]

    @model_validator(mode="after")
    def validate_selection(self) -> SubjectSelection:
        _unique(self.subject_keys, "subjects")
        if (self.mode == "all_pool" and self.subject_keys) or (
            self.mode == "subset" and not self.subject_keys
        ):
            raise ValueError("subject_selection_mode_mismatch")
        return self


class InvestmentSelection(StrictModel):
    activation_channel: Key
    selection: SubjectSelection


class SignalSourceSelection(StrictModel):
    source_key: Key
    source_kind: Literal["ohlcv"]
    activation_channel: Key
    dataset_role: Key
    selection: SubjectSelection


class FactorSelection(StrictModel):
    signal_key: Key
    source_key: Key
    definition_id: NonEmpty
    transforms: tuple[SignalTransformStep, ...]


class ModelSelection(StrictModel):
    family_key: Key
    ordered_signal_keys: tuple[Key, ...] = Field(min_length=1)
    parameter_preset_key: Key | None
    training_preset_key: Key | None
    target_key: Key | None


class IdentityOutput(StrictModel):
    method: Literal["same_security_identity"]
    axis: Literal["investment_security"]


class SecurityMapping(StrictModel):
    source_subject_key: NonEmpty
    investment_security_key: NonEmpty


class MappedOutput(StrictModel):
    method: Literal["explicit_security_mapping"]
    axis: Literal["investment_security"]
    mappings: tuple[SecurityMapping, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_mappings(self) -> MappedOutput:
        _unique(tuple(m.investment_security_key for m in self.mappings), "mapping_targets")
        return self


class ScalarOutput(StrictModel):
    method: Literal["single_subject", "equal_weight_subject_mean"]
    axis: Literal["portfolio_scalar"]


OutputBinding = Annotated[
    IdentityOutput | MappedOutput | ScalarOutput, Field(discriminator="method")
]


class SignalChain(StrictModel):
    sources: tuple[SignalSourceSelection, ...] = Field(min_length=1)
    factors: tuple[FactorSelection, ...] = Field(min_length=1)
    model: ModelSelection
    output: OutputBinding

    @model_validator(mode="after")
    def validate_chain(self) -> SignalChain:
        sources = tuple(s.source_key for s in self.sources)
        signals = tuple(f.signal_key for f in self.factors)
        _unique(sources, "sources")
        _unique(signals, "signals")
        if any(f.source_key not in sources for f in self.factors):
            raise ValueError("factor_source_not_selected")
        if set(sources) != {f.source_key for f in self.factors}:
            raise ValueError("unused_source_selection")
        _unique(self.model.ordered_signal_keys, "model_inputs")
        if set(self.model.ordered_signal_keys) != set(signals):
            raise ValueError("model_inputs_must_reference_all_selected_signals")
        return self


class BranchBase(StrictModel):
    signals: SignalChain
    frequencies: tuple[Frequency, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def validate_frequencies(self) -> BranchBase:
        _unique(self.frequencies, "frequencies")
        return self


class CrossSectionalBranch(BranchBase):
    framework: Literal["cross_sectional"]
    top_k: Annotated[StrictInt, Field(gt=0)]
    holding_buffer_rank: Annotated[StrictInt, Field(gt=0)] | None = None
    allocation: Literal["equal_weight_selected"]

    @model_validator(mode="after")
    def validate_axis(self) -> CrossSectionalBranch:
        if self.holding_buffer_rank is not None and self.holding_buffer_rank < self.top_k:
            raise ValueError("holding_buffer_rank_must_be_at_least_top_k")
        if self.signals.output.axis != "investment_security":
            raise ValueError("cross_sectional_requires_investment_security_scores")
        return self


class TimingRule(StrictModel):
    method: Literal["expanding_percentile_hysteresis"]
    minimum_reference_observations: Annotated[StrictInt, Field(gt=0)]
    entry_percentile: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    exit_percentile: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    risk_map: Annotated[StrictInt, Field(ge=-1, le=1)]
    first_ready_policy: Literal["neutral", "apply_thresholds"]
    reference_frequency: Literal["daily"]
    reference_policy: Literal["finite_observations_strictly_before_current"]
    percentile_tie_policy: Literal["historical_less_than_or_equal"]
    pre_ready_state: Literal["neutral"]
    post_ready_missing_state: Literal["carry_last_valid"]

    @model_validator(mode="after")
    def validate_thresholds(self) -> TimingRule:
        if self.exit_percentile >= self.entry_percentile:
            raise ValueError("timing_exit_must_be_below_entry")
        if self.risk_map not in (-1, 1):
            raise ValueError("timing_risk_map_must_be_signed")
        return self


class TimingBranch(BranchBase):
    framework: Literal["timing"]
    rule: TimingRule
    triggered_target_exposure_percent: Decimal = Field(ge=0, le=100, allow_inf_nan=False)
    neutral_target_exposure_percent: Literal[100]

    @model_validator(mode="after")
    def validate_axis(self) -> TimingBranch:
        if self.signals.output.axis != "portfolio_scalar":
            raise ValueError("timing_requires_explicit_portfolio_scalar")
        return self


StrategyBranch = Annotated[CrossSectionalBranch | TimingBranch, Field(discriminator="framework")]


class ExecutionSelection(StrictModel):
    composition: Literal["latest_base_target_times_exposure"]
    independent_timing_base: Literal["equal_weight_eligible_investments_at_decision"]
    simultaneous_update: Literal["apply_both_then_net_once"]
    execution: Literal["next_legal_investment_session_open"]
    cash: Literal["zero_return_no_leverage"]
    blocked_execution: Literal[
        "preserve_frozen_scale_buy_increments_retry_until_superseded"
    ] = "preserve_frozen_scale_buy_increments_retry_until_superseded"


class FrameworkExperimentSelection(StrictModel):
    schema_version: Literal["v0.25.framework_experiment.v1"]
    investment: InvestmentSelection
    branches: tuple[StrategyBranch, ...] = Field(min_length=1, max_length=2)
    execution: ExecutionSelection

    @model_validator(mode="after")
    def validate_branches(self) -> FrameworkExperimentSelection:
        _unique(tuple(b.framework for b in self.branches), "frameworks")
        return self

    def frequency_pairs(self) -> tuple[tuple[Frequency | None, Frequency | None], ...]:
        """Deterministic grid independent of checkbox ordering; not an execution schedule."""
        order: tuple[Frequency, ...] = ("daily", "weekly", "monthly")
        choices: dict[Framework, tuple[Frequency | None, ...]] = {
            "cross_sectional": (None,),
            "timing": (None,),
        }
        for branch in self.branches:
            choices[branch.framework] = tuple(f for f in order if f in branch.frequencies)
        return tuple(product(choices["cross_sectional"], choices["timing"]))


def validate_output_subjects(
    output: OutputBinding,
    *,
    scored_subject_keys: frozenset[str],
    eligible_investment_keys: frozenset[str],
) -> None:
    """Compiler boundary after resolution; no inferred broadcasts or source fallback."""
    if not scored_subject_keys:
        raise ValueError("model_output_has_no_subjects")
    if isinstance(output, IdentityOutput):
        if not eligible_investment_keys <= scored_subject_keys:
            raise ValueError("investment_score_coverage_missing")
    elif isinstance(output, MappedOutput):
        if not eligible_investment_keys <= {m.investment_security_key for m in output.mappings}:
            raise ValueError("investment_mapping_coverage_mismatch")
        if not {m.source_subject_key for m in output.mappings} <= scored_subject_keys:
            raise ValueError("mapping_source_score_missing")
    elif output.method == "single_subject" and len(scored_subject_keys) != 1:
        raise ValueError("single_subject_output_requires_exactly_one_subject")
