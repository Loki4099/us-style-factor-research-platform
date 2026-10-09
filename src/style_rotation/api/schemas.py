from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.signal.views import SignalTransformStep

QualityState = Literal["ok", "partial", "warning", "error"]


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QualitySummary(ApiModel):
    state: QualityState
    codes: list[str] = Field(default_factory=list)


class ApiContext(ApiModel):
    api_version: Literal["v2"] = "v2"
    system_version: str
    read_only: bool = False


class ApiError(ApiModel):
    code: str
    message: str
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    details: dict[str, object] = Field(default_factory=dict)


class HealthResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    database_revision: str | None


class CurrentRuntimeStatusResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    mode: Literal["active", "maintenance_read_only"]
    research_editing_allowed: bool
    product_operations_allowed: bool
    maintenance_read_only: bool
    workspace_compatibility_epoch: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.release_key
    )
    reason_codes: list[str] = Field(default_factory=list)


class SessionContextResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    actor_key: str
    roles: list[Literal["researcher", "operator"]]
    authentication_source: str


class DomainCapability(ApiModel):
    key: str
    purpose: str
    upstream: list[str]
    delivery_milestone: str
    availability: Literal["available", "planned"]


class CapabilitiesResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    domains: list[DomainCapability]
    endpoints: list[str]
    interface_states: list[str]
    languages: list[Literal["zh-CN", "en"]]


class CurrentAssetPoolSummary(ApiModel):
    asset_pool_revision_id: UUID
    profile: Literal["research_backtest", "production_current"]
    activation_channel: str
    universe_key: str
    membership_mode: str
    coverage_start: date
    coverage_end: date
    available_security_count: int = Field(ge=1)
    release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    generation: int = Field(ge=1)
    market_keys: list[str] = Field(min_length=1)
    instrument_families: list[str] = Field(min_length=1)
    currencies: list[str] = Field(min_length=1)
    calendar_keys: list[str] = Field(min_length=1)
    display_name: str | None = None


class CurrentAssetPoolCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    items: list[CurrentAssetPoolSummary]


class CurrentAssetPoolSelectableAsset(ApiModel):
    security_sid: UUID
    security_key: str
    symbol: str
    name: str
    market_key: str
    instrument_family: str
    venue_mic: str
    currency: str
    calendar_key: str
    available_from: date | None
    available_to: date | None
    interval_count: int = Field(ge=1)
    currently_available: bool


class CurrentAssetPoolSelectableCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    asset_pool_revision_id: UUID
    activation_channel: str
    release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    items: list[CurrentAssetPoolSelectableAsset] = Field(min_length=1)


class AssetInformationSource(ApiModel):
    source_type: str
    label: str
    uri: str | None = None
    as_of: str | None = None


class CurrentAssetInformationResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    security_sid: UUID
    security_key: str
    symbol: str
    name: str
    market_key: str
    instrument_family: str
    venue_mic: str
    currency: str
    calendar_key: str
    available_from: date | None
    available_to: date | None
    currently_available: bool
    information_version: Literal["0.24.0"]
    information_quality: Literal["curated", "identity_only"]
    summary_zh: str
    summary_en: str
    research_notes_zh: str
    research_notes_en: str
    classification: dict[str, str | bool | int | float | None]
    sources: list[AssetInformationSource]
    information_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    updated_at: datetime


class CurrentResearchModelMethod(ApiModel):
    family_key: str
    name: str
    execution_mode: Literal["deterministic", "supervised"]
    minimum_inputs: int = Field(ge=1)
    maximum_inputs: int = Field(ge=1)
    parameter_preset_keys: list[str]
    target_keys: list[str]
    training_preset_keys: list[str]


class CurrentResearchStrategyMethod(ApiModel):
    family_key: str
    variant_key: str
    name: str
    applicable_instrument_families: list[str] = Field(min_length=1)
    decision_schedule_keys: list[Literal["weekly", "monthly"]] = Field(min_length=1)


class CurrentResearchStrategyPreset(ApiModel):
    strategy_variant_key: str
    preset_key: str
    name: str
    description: str
    target_k: int = Field(ge=1)


class CurrentResearchDefenseMethod(ApiModel):
    variant_key: Literal["rsp_spy63_relative_strength_defense"]
    name: str
    research_status: Literal["exploratory", "formal"]


class CurrentResearchMethodScope(ApiModel):
    asset_pool_revision_id: UUID
    activation_channel: str
    release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    universe_key: str
    market_key: str
    instrument_family: str
    currency: str
    calendar_keys: list[str] = Field(min_length=1)
    market_execution_environment_key: str


class CurrentResearchTimingMethod(ApiModel):
    method_key: str
    name: str


class CurrentResearchMethods(ApiModel):
    """Minimal public method choices; the internal registry remains authoritative."""

    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    models: list[CurrentResearchModelMethod] = Field(min_length=1)
    strategies: list[CurrentResearchStrategyMethod] = Field(min_length=1)
    strategy_presets: list[CurrentResearchStrategyPreset] = Field(min_length=1)
    defenses: list[CurrentResearchDefenseMethod]
    timing_methods: list[CurrentResearchTimingMethod] = Field(default_factory=list)


class CurrentResearchMethodCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    scope: CurrentResearchMethodScope
    methods: CurrentResearchMethods


class CurrentExperimentSignalDraft(ApiModel):
    selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    definition_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    transforms: list[SignalTransformStep] = Field(min_length=1)
    broadcast_context: bool = False


class CurrentExperimentModelDraft(ApiModel):
    selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    family_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    ordered_signal_selection_keys: list[str] = Field(min_length=1, max_length=256)
    target_key: str | None = None
    training_preset_key: str | None = None
    dimension_keys: list[str] = Field(default_factory=list, max_length=256)


class CurrentExperimentTimingDraft(ApiModel):
    method_key: str = Field(min_length=1)
    factor_definition_id: str = Field(min_length=1)
    anchor_activation_channel: str = Field(min_length=1)
    anchor_security: str = Field(min_length=1)


class CurrentExperimentStrategyDraft(ApiModel):
    selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    model_selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    strategy_variant_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    strategy_preset_key: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    schedules: list[Literal["weekly", "monthly"]] = Field(min_length=1, max_length=2)
    research_mode: Literal["formal", "exploratory"]
    defense_variant_key: Literal["none", "rsp_spy63_relative_strength_defense"] = "none"
    timing: CurrentExperimentTimingDraft | None = None


class CurrentExperimentAssetSelection(ApiModel):
    mode: Literal["all_pool", "subset"]
    security_sids: list[UUID] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def validate_selection(self) -> CurrentExperimentAssetSelection:
        canonical = sorted(set(self.security_sids), key=str)
        if canonical != self.security_sids:
            raise ValueError("experiment asset Security IDs must be unique and canonical")
        if self.mode == "all_pool" and self.security_sids:
            raise ValueError("all-pool selection must not repeat Security IDs")
        if self.mode == "subset" and not self.security_sids:
            raise ValueError("subset selection requires at least one Security ID")
        return self


class CurrentExperimentDraft(ApiModel):
    """Browser-session choices only; every durable identity is server-owned."""

    profile: Literal["research_backtest"] = "research_backtest"
    activation_channel: str = Field(min_length=1, max_length=200)
    asset_selection: CurrentExperimentAssetSelection
    signals: list[CurrentExperimentSignalDraft] = Field(min_length=1)
    models: list[CurrentExperimentModelDraft] = Field(min_length=1)
    strategies: list[CurrentExperimentStrategyDraft] = Field(min_length=1)


class CurrentExperimentWindowChoicesRequest(ApiModel):
    draft: CurrentExperimentDraft


class CurrentExperimentResolvedWindow(ApiModel):
    requested_start: date
    requested_end: date
    input_history_start: date
    first_factor_ready_session: date
    first_model_prediction_session: date
    first_decision_session: date
    first_execution_session: date
    last_valid_decision_session: date
    last_valid_execution_session: date
    result_end_session: date


class CurrentExperimentWindowChoice(ApiModel):
    choice_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    policy_choice_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str
    is_default: bool
    asset_pool_revision_id: UUID
    asset_pool_release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset_selection_mode: Literal["all_pool", "subset"]
    eligibility_algorithm_key: Literal[
        "dynamic_time_local_pool_v1",
        "strict_fixed_subset_v1",
    ]
    selected_security_count: int = Field(ge=1)
    required_factor_history_sessions: int = Field(ge=0)
    required_model_readiness_sessions: int = Field(ge=0)
    minimum_strategy_population: int = Field(ge=1)
    required_start_population: int = Field(ge=1)
    active_start_population: int = Field(ge=1)
    factor_ready_start_population: int = Field(ge=1)
    expected_member_start_population: int | None = Field(default=None, ge=1)
    minimum_member_coverage_ratio: float = Field(ge=0, le=1)
    minimum_factor_coverage_ratio: float = Field(gt=0, le=1)
    history_dataset_roles: list[str] = Field(min_length=2)
    result_dataset_roles: list[str] = Field(min_length=3)
    history_coverage_start: date
    result_coverage_start: date
    configuration_coverage_end: date
    window: CurrentExperimentResolvedWindow


class CurrentExperimentWindowChoicesResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    choices: list[CurrentExperimentWindowChoice] = Field(min_length=1)


class CurrentExperimentCompileRequest(ApiModel):
    draft: CurrentExperimentDraft
    window_choice_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class CurrentExperimentCompilationResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    compiled_experiment_id: UUID
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    compiled_at: datetime
    window_choice_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset_pool_revision_id: UUID
    market_execution_environment_key: str = Field(min_length=1)
    signal_count: int = Field(ge=1)
    model_count: int = Field(ge=1)
    branch_count: int = Field(ge=1)
    schedule_keys: list[Literal["weekly", "monthly"]] = Field(min_length=1)


ExperimentStageKey = Literal[
    "resolve_inputs",
    "resolve_window",
    "resolve_or_materialize_factors",
    "materialize_signals",
    "assemble_training_context",
    "train_and_score_daily_model",
    "sample_decision_schedule",
    "build_strategy_targets",
    "simulate_backtest",
    "evaluate_results",
]


class CurrentExperimentTaskSubmitRequest(ApiModel):
    compiled_experiment_id: UUID
    idempotency_key: UUID


class CurrentProductPromotionRequest(ApiModel):
    source_experiment_run_id: UUID
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,95}$")
    display_name: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=4000)
    user_confirmation: Literal[True]


class CurrentProductPromotionResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    product_definition_id: UUID
    product_version_id: UUID
    product_research_evidence_id: UUID
    product_key: str
    version_number: int = Field(ge=1)
    product_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    warning_codes: list[str] = Field(default_factory=list)
    reused: bool


class CurrentProductSummary(ApiModel):
    product_definition_id: UUID
    product_key: str
    display_name: str
    description: str | None
    lifecycle_state: Literal["not_activated", "active", "suspended", "invalidated"]
    deployment_generation: int = Field(ge=0)
    active_product_version_id: UUID | None
    latest_version_number: int = Field(ge=1)
    decision_schedule_key: Literal["daily", "weekly", "monthly"]
    production_activation_channel: str
    market_key: str | None = None
    instrument_family: str | None = None
    recommendation_state: Literal["current", "degraded", "unavailable"]
    recommendation_decision_session: date | None
    recommendation_effective_session: date | None
    warning_codes: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class CurrentProductCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    items: list[CurrentProductSummary] = Field(default_factory=list)


class CurrentProductVersion(ApiModel):
    product_version_id: UUID
    version_number: int = Field(ge=1)
    semantic_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision_schedule_key: Literal["daily", "weekly", "monthly"]
    production_activation_channel: str
    market_execution_environment_key: str
    model_keys: list[str]
    strategy_keys: list[str]
    warning_codes: list[str]
    created_at: datetime


class CurrentProductEvidence(ApiModel):
    product_research_evidence_id: UUID
    source_experiment_identity: str
    source_plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    benchmark_subject_security_key: str
    benchmark_dataset_revision_id: UUID
    coverage_start: date
    coverage_end: date
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    warning_codes: list[str]


class CurrentProductRecommendationMember(ApiModel):
    member_role: Literal["risk", "defense", "reserve"]
    member_key: str
    security_sid: UUID | None
    security_key: str | None
    symbol: str | None
    name: str | None
    rank: int | None = Field(default=None, ge=1)
    score: float | None
    selected: bool
    retained_by_buffer: bool
    target_weight: float = Field(ge=0, le=1)
    missing_reason: str | None


class CurrentProductRecommendation(ApiModel):
    product_recommendation_id: UUID
    product_version_id: UUID
    decision_session: date
    decision_cutoff_at: datetime
    effective_session: date
    data_known_at: datetime
    published_at: datetime
    asset_pool_revision_id: UUID
    quality_gate_id: UUID
    schedule_id: UUID
    signal_transformation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    product_model_state_id: UUID | None
    strategy_identity: str = Field(pattern=r"^[0-9a-f]{64}$")
    warning_codes: list[str]
    members: list[CurrentProductRecommendationMember] = Field(min_length=1)


class CurrentProductRun(ApiModel):
    product_run_id: UUID
    product_version_id: UUID
    decision_session: date
    status: Literal["planned", "running", "completed", "failed", "cancelled"]
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    asset_pool_revision_id: UUID | None
    product_recommendation_id: UUID | None
    attempt_count: int = Field(ge=0)
    failure_code: str | None
    warning_codes: list[str]


class CurrentProductBacktestPoint(ApiModel):
    session_date: date
    gross_nav: float = Field(gt=0)
    net_nav: float = Field(gt=0)
    benchmark_nav: float = Field(gt=0)
    drawdown: float = Field(le=0)


class CurrentProductBacktest(ApiModel):
    cost_profile_key: Literal["standard_10bps_per_side", "stress_20bps_per_side"]
    coverage_start: date
    coverage_end: date
    total_point_count: int = Field(ge=1)
    metrics: list[dict[str, object]]
    windows: list[dict[str, object]]
    series: list[CurrentProductBacktestPoint] = Field(min_length=1)


class CurrentProductMethod(ApiModel):
    factors: list[dict[str, object]]
    signals: list[dict[str, object]]
    model: dict[str, object]
    strategy: dict[str, object]
    defense: dict[str, object] | None


class CurrentProductDetailResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    summary: CurrentProductSummary
    versions: list[CurrentProductVersion] = Field(min_length=1)
    selected_version_id: UUID
    evidence: CurrentProductEvidence
    method: CurrentProductMethod
    backtests: list[CurrentProductBacktest] = Field(min_length=2)
    current_recommendation: CurrentProductRecommendation | None
    recommendation_history: list[CurrentProductRecommendation]
    runs: list[CurrentProductRun]


class CurrentProductMetadataUpdateRequest(ApiModel):
    display_name: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=4000)


class CurrentProductLifecycleRequest(ApiModel):
    product_version_id: UUID | None = None
    expected_generation: int = Field(ge=0)


class CurrentProductLifecycleResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    product_key: str
    product_version_id: UUID
    lifecycle_state: Literal["active", "suspended"]
    generation: int = Field(ge=1)
    warning_codes: list[str]


class CurrentProductRunResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    product_key: str
    product_version_id: UUID
    product_run_id: UUID
    decision_session: date
    status: Literal["completed", "failed"]
    product_recommendation_id: UUID | None
    reused: bool
    warning_codes: list[str]
    failure_code: str | None


class CurrentProductRetirementRequest(ApiModel):
    archive_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(min_length=1, max_length=96)


class CurrentExperimentProgressEvent(ApiModel):
    experiment_run_id: UUID | None
    stage_key: ExperimentStageKey
    completed_units: int = Field(ge=0)
    total_units: int = Field(ge=1)
    status: Literal["pending", "running", "completed", "failed", "cancelled"]
    updated_at: datetime


class CurrentExperimentStageDiagnostic(ApiModel):
    stage_key: ExperimentStageKey
    status: Literal["pending", "running", "completed", "failed", "cancelled"]
    completed_units: int = Field(ge=0)
    total_units: int = Field(ge=1)
    started_at: datetime
    updated_at: datetime
    elapsed_seconds: float = Field(ge=0)


class CurrentExperimentTaskFailure(ApiModel):
    kind: Literal["contract_validation", "infrastructure", "runtime", "internal"]
    retryable: bool
    stage_key: ExperimentStageKey | None
    last_completed_stage: ExperimentStageKey | None
    error_type: str
    summary: str
    occurred_at: datetime


class CurrentExperimentTaskAttempt(ApiModel):
    attempt_number: int = Field(ge=1)
    status: Literal["running", "completed", "incomplete", "failed", "cancelled"]
    started_at: datetime
    finished_at: datetime | None
    stages: list[CurrentExperimentStageDiagnostic] = Field(default_factory=list)
    failure: CurrentExperimentTaskFailure | None


class CurrentExperimentBranchFailure(ApiModel):
    cell_request_id: UUID
    experiment_run_id: UUID | None
    stage_key: ExperimentStageKey
    blocked_stages: list[ExperimentStageKey] = Field(default_factory=list)
    error_type: str
    summary: str
    occurred_at: datetime


class CurrentExperimentTaskSummaryResponse(ApiModel):
    """Compact, revisioned task state used by the browser polling loop."""

    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    task_id: UUID
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["queued", "running", "completed", "incomplete", "failed", "cancelled"]
    submitted_at: datetime
    updated_at: datetime
    revision: int = Field(ge=0)
    current_stage: ExperimentStageKey | None
    current_stage_completed_units: int = Field(ge=0)
    current_stage_total_units: int = Field(ge=0)
    current_stage_elapsed_seconds: float | None = Field(default=None, ge=0)
    completed_stage_count: int = Field(ge=0, le=10)
    total_stage_count: int = Field(ge=1)
    result_available: bool
    successful_branch_count: int = Field(ge=0)
    failed_branch_count: int = Field(ge=0)
    product_promotion_allowed: bool
    attempt_count: int = Field(ge=0)
    maximum_attempts: int = Field(ge=1, le=3)
    cancellation_requested: bool
    retry_available: bool
    failure: CurrentExperimentTaskFailure | None = None
    error_summary: str | None = None


class CurrentExperimentTaskResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    task_id: UUID
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["queued", "running", "completed", "incomplete", "failed", "cancelled"]
    submitted_at: datetime
    updated_at: datetime
    revision: int = Field(ge=0)
    current_stage: ExperimentStageKey | None
    completed_stage_count: int = Field(ge=0, le=10)
    total_stage_count: int = Field(ge=1)
    result_available: bool
    successful_branch_count: int = Field(ge=0)
    failed_branch_count: int = Field(ge=0)
    product_promotion_allowed: bool
    attempt_count: int = Field(ge=0)
    maximum_attempts: int = Field(ge=1, le=3)
    cancellation_requested: bool
    retry_available: bool
    input_bundle_reused: bool | None = None
    input_load_elapsed_seconds: float | None = Field(default=None, ge=0)
    failure: CurrentExperimentTaskFailure | None = None
    error_summary: str | None = None
    stage_diagnostics: list[CurrentExperimentStageDiagnostic] = Field(default_factory=list)
    attempts: list[CurrentExperimentTaskAttempt] = Field(default_factory=list)
    events: list[CurrentExperimentProgressEvent] = Field(default_factory=list)
    branch_failures: list[CurrentExperimentBranchFailure] = Field(default_factory=list)


class CurrentExperimentResultMetric(ApiModel):
    scope: Literal["strategy", "benchmark", "relative"]
    metric_key: Literal["cagr", "cagr_spread", "sharpe_ratio", "maximum_drawdown"]
    value: float | None
    reason_code: str | None
    observation_count: int = Field(ge=1)


class CurrentExperimentResultWindow(ApiModel):
    window_key: Literal["full_history", "trailing_10_years", "trailing_4_years", "trailing_1_year"]
    availability_status: Literal["eligible", "excluded"]
    exclusion_reason: str | None
    requested_start: date
    requested_end: date
    resolved_start: date | None
    resolved_end: date | None
    observation_count: int = Field(ge=0)
    metrics: list[CurrentExperimentResultMetric] = Field(default_factory=list)


class CurrentExperimentResultSeriesPoint(ApiModel):
    session_date: date
    gross_nav: float = Field(gt=0)
    net_nav: float = Field(gt=0)
    benchmark_nav: float = Field(gt=0)
    drawdown: float = Field(le=0)


class CurrentExperimentExecutionStats(ApiModel):
    session_count: int = Field(ge=1)
    decision_count: int = Field(ge=1)
    trade_count: int = Field(ge=0)
    unique_traded_security_count: int = Field(ge=0)
    input_panel_reused: bool
    gross_path_reused: bool


class CurrentExperimentTimingResult(ApiModel):
    method_key: str
    factor_definition_id: str
    anchor_security: str
    observation_count: int
    decision_count: int
    fingerprint: str


class CurrentExperimentPerformance(ApiModel):
    quality_status: str
    execution_stats: CurrentExperimentExecutionStats
    windows: list[CurrentExperimentResultWindow] = Field(min_length=1)
    total_path_points: int = Field(ge=1)
    returned_path_points: int = Field(ge=1)
    series: list[CurrentExperimentResultSeriesPoint] = Field(min_length=1)


class CurrentExperimentBranchResult(CurrentExperimentPerformance):
    timing: CurrentExperimentTimingResult | None = None
    experiment_run_id: UUID
    result_id: UUID
    evaluation_id: UUID
    model_member_id: str
    strategy_member_id: str
    strategy_variant_key: str
    strategy_preset_key: str
    schedule_key: Literal["daily", "weekly", "monthly"]
    cost_profile_key: Literal["standard_10bps_per_side", "stress_20bps_per_side"]
    defense_variant_key: Literal["none", "rsp_spy63_relative_strength_defense"]


class CurrentExperimentResultResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: str = Field(
        default_factory=lambda: runtime_contract_release().manifest.contract_version
    )
    task_id: UUID
    task_status: Literal["completed", "incomplete"]
    product_promotion_allowed: bool
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_context_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset_pool_revision_id: UUID
    requested_start: date
    requested_end: date
    branches: list[CurrentExperimentBranchResult] = Field(min_length=1)
    branch_failures: list[CurrentExperimentBranchFailure] = Field(default_factory=list)
