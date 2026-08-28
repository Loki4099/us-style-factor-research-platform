from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.contracts import (
    DailyRefreshAvailabilityPolicy,
    load_daily_refresh_policy,
)
from style_rotation.factor.library_contracts import StrictModel

_INTERVAL_POLICY_RELATIVE_PATH = Path(
    "v0.23/policies/result_interval_diagnostics.v0.23.0.json"
)
_RECOMMENDATION_POLICY_RELATIVE_PATH = Path(
    "v0.23/policies/product_recommendation_continuity.v0.23.0.json"
)


def _workspace_file(relative_path: Path) -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / relative_path
        if candidate.is_file():
            return candidate
    raise RuntimeError(f"current v0.23 policy was not found: {relative_path}")


DEFAULT_RESULT_INTERVAL_POLICY_PATH = _workspace_file(
    _INTERVAL_POLICY_RELATIVE_PATH
)
DEFAULT_PRODUCT_RECOMMENDATION_POLICY_PATH = _workspace_file(
    _RECOMMENDATION_POLICY_RELATIVE_PATH
)


class ResultIntervalWindowPolicy(StrictModel):
    ordinal: int = Field(ge=0)
    window_key: Literal[
        "full_history",
        "trailing_10_years",
        "trailing_4_years",
        "trailing_1_year",
    ]
    trailing_calendar_years: int | None = Field(default=None, ge=1)
    initialization_policy: Literal["source_path", "carry_in"]
    public: bool

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.window_key == "full_history":
            if self.trailing_calendar_years is not None:
                raise ValueError("full history cannot declare trailing years")
            if self.initialization_policy != "source_path":
                raise ValueError("full history must retain the source path initialization")
        elif self.trailing_calendar_years is None:
            raise ValueError("trailing windows require a calendar-year count")
        elif self.initialization_policy != "carry_in":
            raise ValueError("trailing windows must use carry-in initialization")
        return self


class ResultIntervalDiagnosticPolicy(StrictModel):
    schema_version: Literal["v0.23.result_interval_diagnostics.v1"]
    policy_version: int = Field(ge=1)
    status: Literal["wp0_frozen"]
    methodology_key: Literal["current-result-interval-carry-in-v1"]
    as_of_basis: Literal["source_result_effective_end"]
    source_path_basis: Literal["complete_frozen_strategy_benchmark_nav"]
    risk_free_basis: Literal["portfolio_evaluation_context_reserve_intervals"]
    annualization_calendar_days: Literal["365.2425"]
    annualization_trading_sessions: Literal[252]
    full_history_first_return_basis: Literal["nav_0_over_initial_wealth_1"]
    subwindow_first_return_basis: Literal[
        "resolved_start_nav_over_prior_session_nav"
    ]
    maximum_drawdown_basis: Literal[
        "window_local_peak_from_normalized_wealth_1"
    ]
    series_operation_order: Literal["slice_then_downsample"]
    read_path_mutation_policy: Literal["forbidden"]
    windows: tuple[ResultIntervalWindowPolicy, ...]
    primary_metrics: tuple[str, ...]
    full_history_parity_scopes: tuple[
        Literal["strategy_absolute", "relative"], ...
    ]
    export_contract: Literal["new_immutable_diagnostic_bundle"]
    series_identity_fields: tuple[str, ...]

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        expected_windows = (
            ("full_history", None),
            ("trailing_10_years", 10),
            ("trailing_4_years", 4),
            ("trailing_1_year", 1),
        )
        actual = tuple(
            (window.window_key, window.trailing_calendar_years)
            for window in sorted(self.windows, key=lambda item: item.ordinal)
            if window.public
        )
        if actual != expected_windows:
            raise ValueError("current public interval windows must be full/10y/4y/1y")
        if tuple(window.ordinal for window in self.windows) != tuple(
            range(len(self.windows))
        ):
            raise ValueError("result interval window ordinals must be contiguous")
        required_metrics = {
            "strategy.cagr",
            "benchmark.cagr",
            "relative.cagr_spread",
            "strategy.sharpe_ratio",
            "strategy.maximum_drawdown",
        }
        if set(self.primary_metrics) != required_metrics:
            raise ValueError("result interval primary metrics changed from the frozen set")
        required_identity = {
            "diagnostic_id",
            "diagnostic_fingerprint",
            "methodology_key",
            "window_key",
            "requested_start",
            "requested_end",
            "resolved_start",
            "resolved_end",
        }
        if set(self.series_identity_fields) != required_identity:
            raise ValueError("interval series identity fields changed from the frozen set")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


class RecommendationLifecyclePolicy(StrictModel):
    active: Literal["executable_and_successor_enabled"]
    suspended: Literal[
        "last_known_good_visible_non_executable_successor_disabled"
    ]
    retired: Literal["historical_only"]
    invalidated: Literal["historical_only"]


class RecommendationPricingPolicy(StrictModel):
    target_weight_visibility_when_stale: Literal["visible"]
    ranking_visibility_when_stale: Literal["visible"]
    reference_amount_when_stale: Literal["unavailable"]
    reference_shares_when_stale: Literal["unavailable"]
    freshness_scope: Literal["exact_product_target_assets_and_dataset_identity"]


class RecommendationRankingPolicy(StrictModel):
    source: Literal["frozen_input_aggregation_strategy_merge_stages"]
    read_time_reranking: Literal[False]
    etf_default_count: Literal[20]
    etf_full_count: Literal[20]
    stock_default_page_size: Literal[50]
    maximum_page_size: int = Field(ge=50, le=100)
    cursor_identity_fields: tuple[str, ...]
    member_identity_fields: tuple[str, ...]
    core_ranking_excludes_defense_and_reserve: Literal[True]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if set(self.cursor_identity_fields) != {
            "recommendation_id",
            "recommendation_fingerprint",
            "last_rank",
            "security_id",
        }:
            raise ValueError("recommendation cursor identity is incomplete")
        if set(self.member_identity_fields) != {
            "security_id",
            "asset_key",
            "registry_release_id",
            "profile_identity",
        }:
            raise ValueError("recommendation member identity is incomplete")
        return self


class RecommendationWorkerPolicy(StrictModel):
    standard_startup_default: Literal[True]
    research_only_opt_out: Literal[True]
    failure_scope: Literal["product_capability_degraded_only"]
    persistent_work_ledger: Literal[True]
    attempt_states: tuple[
        Literal["pending", "running", "succeeded", "failed"], ...
    ]

    @model_validator(mode="after")
    def validate_attempt_states(self) -> Self:
        if self.attempt_states != ("pending", "running", "succeeded", "failed"):
            raise ValueError("recommendation attempt states changed from the frozen ledger")
        return self


class ProductRecommendationContinuityPolicy(StrictModel):
    schema_version: Literal["v0.23.product_recommendation_continuity.v1"]
    policy_version: int = Field(ge=1)
    status: Literal["wp0_frozen"]
    current_head_projection: Literal[
        "latest_valid_append_only_activation_event"
    ]
    source_kinds: tuple[
        Literal["bootstrap_research", "completed_oos_decision"], ...
    ]
    recommendation_states: tuple[
        Literal[
            "current",
            "pending_successor",
            "carried_forward_degraded",
            "unavailable",
            "suspended_non_executable",
        ],
        ...,
    ]
    successor_failure_states_that_preserve_last_known_good: tuple[str, ...]
    bootstrap_oos_policy: Literal["not_oos_never_enters_product_accounting"]
    bootstrap_source_policy: Literal[
        "latest_completed_cadence_from_exact_current_inputs"
    ]
    backtest_terminal_holdings_policy: Literal[
        "forbidden_as_current_recommendation"
    ]
    observation_clock: Literal[
        "observation_known_at_not_after_decision_cutoff"
    ]
    publication_clock: Literal[
        "artifact_may_publish_within_versioned_post_close_grace"
    ]
    daily_refresh_policy: Literal[
        "v0.23/policies/daily_refresh_availability.v0.23.0.json"
    ]
    grace_timezone: Literal["America/New_York"]
    grace_deadline_local: str = Field(pattern=r"^\d{2}:\d{2}$")
    lifecycle: RecommendationLifecyclePolicy
    pricing: RecommendationPricingPolicy
    ranking: RecommendationRankingPolicy
    worker: RecommendationWorkerPolicy

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        if self.source_kinds != ("bootstrap_research", "completed_oos_decision"):
            raise ValueError("current recommendation source kinds changed")
        if set(self.recommendation_states) != {
            "current",
            "pending_successor",
            "carried_forward_degraded",
            "unavailable",
            "suspended_non_executable",
        }:
            raise ValueError("current recommendation states changed")
        required_lkg_failures = {
            "waiting_for_input",
            "running",
            "missing",
            "failed",
            "provider_failed",
        }
        if set(self.successor_failure_states_that_preserve_last_known_good) != (
            required_lkg_failures
        ):
            raise ValueError("last-known-good preservation states changed")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))

    def validate_daily_refresh_grace(
        self, policy: DailyRefreshAvailabilityPolicy
    ) -> None:
        if self.grace_timezone != policy.timezone:
            raise ValueError("recommendation and daily refresh timezones differ")
        if self.grace_deadline_local != policy.decision_grace_deadline_local:
            raise ValueError("recommendation and daily refresh grace deadlines differ")


def load_result_interval_policy(
    path: Path = DEFAULT_RESULT_INTERVAL_POLICY_PATH,
) -> ResultIntervalDiagnosticPolicy:
    return ResultIntervalDiagnosticPolicy.model_validate_json(
        path.read_text(encoding="utf-8")
    )


def load_product_recommendation_policy(
    path: Path = DEFAULT_PRODUCT_RECOMMENDATION_POLICY_PATH,
    *,
    daily_refresh_policy: DailyRefreshAvailabilityPolicy | None = None,
) -> ProductRecommendationContinuityPolicy:
    policy = ProductRecommendationContinuityPolicy.model_validate_json(
        path.read_text(encoding="utf-8")
    )
    policy.validate_daily_refresh_grace(
        daily_refresh_policy or load_daily_refresh_policy()
    )
    return policy
