"""Nested value objects used by the v0.24 Research Method Registry."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from style_rotation.core.contract_types import Key, StrictModel

CanonicalDecimal = Annotated[
    str,
    StringConstraints(pattern=r"^-?(?:0|[1-9]\d*)\.\d{18}$"),
]


class DatasetFieldRefSeed(StrictModel):
    """Reference one concrete field in the v0.24 Data Contract Registry."""

    dataset_key: Key
    field_name: Key


class ExpandingPercentileTimingRuleSeed(StrictModel):
    """Asset selection belongs to the strategy binding, never to the factor formula."""

    rule_type: Literal["expanding_percentile_hysteresis"]
    minimum_reference_observations: int = Field(ge=1)
    entry_percentile: CanonicalDecimal
    exit_percentile: CanonicalDecimal
    risk_map: Literal[1, -1]
    percentile_tie_policy: Literal["historical_less_than_or_equal"]
    reference_policy: Literal["finite_observations_strictly_before_current"]
    first_ready_policy: Literal["neutral", "apply_thresholds"]
    pre_ready_state: Literal["neutral"]
    post_ready_missing_state: Literal["carry_last_valid"]
    observation_frequency: Literal["daily"]
    activation: Literal["next_session"]

    @model_validator(mode="after")
    def validate_thresholds(self) -> ExpandingPercentileTimingRuleSeed:
        if (
            not Decimal(0)
            <= Decimal(self.exit_percentile)
            < Decimal(self.entry_percentile)
            <= Decimal(1)
        ):
            raise ValueError("Timing thresholds must satisfy 0 <= exit < entry <= 1")
        return self


class MarketTimingInputBindingSeed(StrictModel):
    scope: Literal["MARKET"]
    factor_definition_id: str = Field(min_length=1)
    anchor_security: str = Field(min_length=1)
    factor_series_revision_id: str = Field(min_length=1)


class ScalarRiskOverlayRuleSeed(StrictModel):
    neutral_exposure: CanonicalDecimal
    defensive_floor: CanonicalDecimal
    cash_mode: Literal["CASH_ZERO"]

    @model_validator(mode="after")
    def validate_exposure(self) -> ScalarRiskOverlayRuleSeed:
        if Decimal(self.neutral_exposure) != 1:
            raise ValueError("Scalar overlay neutral exposure must equal one")
        if not Decimal(0) <= Decimal(self.defensive_floor) <= 1:
            raise ValueError("Scalar overlay floor must be inside [0, 1]")
        return self


class MarketTimingMethodSeed(StrictModel):
    method_key: Key
    name: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    rule: ExpandingPercentileTimingRuleSeed
    allocation: ScalarRiskOverlayRuleSeed
    input_dataset_field_ref: DatasetFieldRefSeed
    output_dataset_field_ref: DatasetFieldRefSeed
    parent_target_sources: tuple[Literal["cross_sectional", "fixed_basket"], ...]
    target_composition: Literal["latest_legal_parent_target_times_scalar"]
    execution: Literal["net_once_next_legal_open_retry_exact_target"]
    identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_method(self) -> MarketTimingMethodSeed:
        if set(self.parent_target_sources) != {"cross_sectional", "fixed_basket"}:
            raise ValueError("Market timing must support rotation and independent basket research")
        if set(self.identity_fields) != {
            "parent_target_id", "parent_target_fingerprint", "timing_stream_fingerprint",
            "allocation_rule", "calendar_revision_id", "execution_sessions",
        }:
            raise ValueError("Market timing target identity is incomplete")
        return self


class SecurityRefSeed(StrictModel):
    """Resolve one Security from the exact data bindings pinned by a run."""

    security_key: Key
    resolution_policy: Literal["exactly_one_security_in_pinned_run_data_bindings"]


class PresetSeed(StrictModel):
    preset_key: Key
    name: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    semantics: dict[str, object]


class TargetSeed(StrictModel):
    target_key: Key
    name: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    semantics: dict[str, object]


class StrategyParameterPresetSeed(StrictModel):
    strategy_variant_key: Key
    preset_key: Key
    name: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    parameters: dict[str, object] = Field(min_length=1)


class DefensePolicyRef(StrictModel):
    variant_key: Key
    version_number: int = Field(ge=1)


class DefenseSeed(StrictModel):
    family_key: Key
    variant_key: Key
    name: str = Field(min_length=1, max_length=240)
    research_hypothesis: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    implementation_key: str = Field(min_length=1, max_length=240)
    allocation_policy: dict[str, object]
    applicable_market_keys: tuple[Literal["CN", "US"], ...] = Field(min_length=1)
    applicable_instrument_families: tuple[Key, ...] = Field(min_length=1)
    required_universe_keys: tuple[Key, ...] = Field(min_length=1)
    timing_policy_ref: DefensePolicyRef | None = None
    defensive_allocation_policy_ref: DefensePolicyRef | None = None
    research_status: Literal["exploratory", "parity", "formal"] | None = None


class DefenseBudgetPairSeed(StrictModel):
    risk_budget: CanonicalDecimal
    defense_budget: CanonicalDecimal

    @model_validator(mode="after")
    def validate_budget_pair(self) -> DefenseBudgetPairSeed:
        risk = Decimal(self.risk_budget)
        defense = Decimal(self.defense_budget)
        if not Decimal(0) <= risk <= Decimal(1):
            raise ValueError("Defense risk budget must be inside [0, 1]")
        if not Decimal(0) <= defense <= Decimal(1):
            raise ValueError("Defense budget must be inside [0, 1]")
        if risk + defense != Decimal(1):
            raise ValueError("Defense risk and defense budgets must sum exactly to one")
        return self


class FixedDefenseBudgetRuleSeed(StrictModel):
    rule_type: Literal["fixed_budget"]
    budget: DefenseBudgetPairSeed


class MovingAverageTieredBudgetRuleSeed(StrictModel):
    rule_type: Literal["moving_average_tiered_budget"]
    reference_security: SecurityRefSeed
    price_field: Literal["close_adj"]
    moving_average_window_sessions: int = Field(ge=2)
    indicator_key: Literal["spy_close_div_sma200_minus_one"]
    upper_threshold: CanonicalDecimal
    lower_threshold: CanonicalDecimal
    above_upper: DefenseBudgetPairSeed
    middle: DefenseBudgetPairSeed
    below_lower: DefenseBudgetPairSeed
    boundary_policy: Literal["strict_outer_inclusive_middle"]

    @model_validator(mode="after")
    def validate_tiers(self) -> MovingAverageTieredBudgetRuleSeed:
        upper = Decimal(self.upper_threshold)
        lower = Decimal(self.lower_threshold)
        if not Decimal(-1) <= lower < upper <= Decimal(1):
            raise ValueError("Defense timing thresholds must be ordered inside [-1, 1]")
        defense_budgets = tuple(
            Decimal(item.defense_budget)
            for item in (self.above_upper, self.middle, self.below_lower)
        )
        if tuple(sorted(defense_budgets)) != defense_budgets:
            raise ValueError("Defense budget tiers must not decrease as the regime weakens")
        return self


class RspSpy63RelativeStrengthExposureRuleSeed(StrictModel):
    rule_type: Literal["rsp_spy63_relative_strength_exposure"]
    source_factor_definition_id: Literal["context.RSP_SPY_REL_LOGRET_63"]
    score_transform: Literal["negative_of_factor_value"]
    threshold_quantile: CanonicalDecimal
    threshold_schedule: Literal["annual_expanding"]
    purge_scheduled_weeks: Literal[13]
    alert_comparison: Literal["greater_than_or_equal"]
    minimum_defense_scheduled_weeks: Literal[1]
    risk_priority: Literal[True]
    risk_clear_exit: Literal["immediate_after_minimum_week"]
    normal: DefenseBudgetPairSeed
    defense: DefenseBudgetPairSeed

    @model_validator(mode="after")
    def validate_frozen_method(self) -> RspSpy63RelativeStrengthExposureRuleSeed:
        if Decimal(self.threshold_quantile) != Decimal("0.75"):
            raise ValueError("Relative-strength defense threshold quantile is frozen at q75")
        if (
            Decimal(self.normal.risk_budget),
            Decimal(self.normal.defense_budget),
            Decimal(self.defense.risk_budget),
            Decimal(self.defense.defense_budget),
        ) != (Decimal(1), Decimal(0), Decimal("0.5"), Decimal("0.5")):
            raise ValueError(
                "Relative-strength defense states are frozen at NORMAL=1.0, DEFENSE=0.5"
            )
        return self


DefenseTimingRuleSeed = Annotated[
    FixedDefenseBudgetRuleSeed
    | MovingAverageTieredBudgetRuleSeed
    | RspSpy63RelativeStrengthExposureRuleSeed,
    Field(discriminator="rule_type"),
]


class DefenseTimingInputPolicySeed(StrictModel):
    market_timing_signal_required: bool
    known_at_required: bool
    missing_input_policy: Literal["fail"]
    stale_input_policy: Literal["fail"]
    decision_cutoff: Literal["scheduled_session_close"]
    execution_policy: Literal["next_common_session_open_adj"]


class ReserveAccrualPolicySeed(StrictModel):
    rate_field_ref: DatasetFieldRefSeed
    availability_field_ref: DatasetFieldRefSeed
    dataset_role: Key
    series_key: Literal["dgs3mo_daily"]
    day_count: Literal["act_365"]
    missing_input_policy: Literal["fail"]


class ReserveBalanceSeed(StrictModel):
    balance_key: Literal["usd_cash_reserve"]
    balance_type: Literal["uninvested_cash"]
    component_role: Literal["reserve_balance"]
    currency: Literal["USD"]
    target_weight_source: Literal["defense_budget"]
    sleeve_weight: CanonicalDecimal
    accrual_policy: ReserveAccrualPolicySeed

    @model_validator(mode="after")
    def validate_weight(self) -> ReserveBalanceSeed:
        if Decimal(self.sleeve_weight) != Decimal(1):
            raise ValueError("A reserve-only allocation must assign its full sleeve to cash")
        return self


class DefenseAllocationPolicySeed(StrictModel):
    family_key: Key
    variant_key: Key
    name: str = Field(min_length=1, max_length=240)
    formula_identity: str = Field(min_length=1)
    research_hypothesis: str = Field(min_length=1)
    version_number: int = Field(ge=1)
    implementation_key: str = Field(min_length=1, max_length=240)
    research_status: Literal["exploratory", "parity", "formal"]
    formal_eligible: bool
    rebalance_policy: Literal["with_strategy", "union_with_weekly_policy"]
    reserve_balance: ReserveBalanceSeed

    @model_validator(mode="after")
    def validate_policy(self) -> DefenseAllocationPolicySeed:
        if self.research_status == "formal" and not self.formal_eligible:
            raise ValueError("A formal Defensive Allocation must be formal eligible")
        return self
