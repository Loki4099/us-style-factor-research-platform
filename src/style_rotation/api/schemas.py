from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from style_rotation.config.current_release import current_release_manifest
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
        default_factory=lambda: current_release_manifest().workspace_epoch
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
    eligible_security_count: int = Field(ge=1)
    release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    generation: int = Field(ge=1)


class CurrentAssetPoolCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: Literal["0.24.0"] = "0.24.0"
    items: list[CurrentAssetPoolSummary]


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
    decision_schedule_keys: list[Literal["weekly", "monthly"]] = Field(min_length=1)


class CurrentResearchStrategyPreset(ApiModel):
    strategy_variant_key: str
    preset_key: str
    name: str
    description: str


class CurrentResearchDefenseMethod(ApiModel):
    variant_key: Literal["rsp_spy63_relative_strength_defense"]
    name: str
    research_status: Literal["exploratory", "formal"]


class CurrentResearchMethods(ApiModel):
    """Minimal public method choices; the internal registry remains authoritative."""

    contract_version: Literal["0.24.0"] = "0.24.0"
    models: list[CurrentResearchModelMethod] = Field(min_length=1)
    strategies: list[CurrentResearchStrategyMethod] = Field(min_length=1)
    strategy_presets: list[CurrentResearchStrategyPreset] = Field(min_length=1)
    defenses: list[CurrentResearchDefenseMethod]


class CurrentResearchMethodCatalogResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: Literal["0.24.0"] = "0.24.0"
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


class CurrentExperimentStrategyDraft(ApiModel):
    selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    model_selection_key: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    strategy_variant_key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    strategy_preset_key: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    schedules: list[Literal["weekly", "monthly"]] = Field(min_length=1, max_length=2)
    research_mode: Literal["formal", "exploratory"]
    defense_variant_key: Literal["none", "rsp_spy63_relative_strength_defense"] = "none"


class CurrentExperimentDraft(ApiModel):
    """Browser-session choices only; every durable identity is server-owned."""

    profile: Literal["research_backtest"] = "research_backtest"
    activation_channel: str = Field(min_length=1, max_length=200)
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
    policy_choice_key: Literal["full_cycle_2007"]
    label: str
    is_default: bool
    asset_pool_revision_id: UUID
    asset_pool_release_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    window: CurrentExperimentResolvedWindow


class CurrentExperimentWindowChoicesResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: Literal["0.24.0"] = "0.24.0"
    choices: list[CurrentExperimentWindowChoice] = Field(min_length=1)


class CurrentExperimentCompileRequest(ApiModel):
    draft: CurrentExperimentDraft
    window_choice_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class CurrentExperimentCompilationResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: Literal["0.24.0"] = "0.24.0"
    compiled_experiment_id: UUID
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    compiled_at: datetime
    window_choice_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    asset_pool_revision_id: UUID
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
    contract_version: Literal["0.24.0"] = "0.24.0"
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
    contract_version: Literal["0.24.0"] = "0.24.0"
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
    window_key: Literal[
        "full_history", "trailing_10_years", "trailing_4_years", "trailing_1_year"
    ]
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


class CurrentExperimentBranchResult(ApiModel):
    experiment_run_id: UUID
    result_id: UUID
    evaluation_id: UUID
    model_member_id: str
    strategy_member_id: str
    strategy_variant_key: str
    strategy_preset_key: str
    schedule_key: Literal["weekly", "monthly"]
    cost_profile_key: Literal["standard_10bps_per_side", "stress_20bps_per_side"]
    defense_variant_key: Literal["none", "rsp_spy63_relative_strength_defense"]
    quality_status: str
    execution_stats: CurrentExperimentExecutionStats
    windows: list[CurrentExperimentResultWindow] = Field(min_length=1)
    total_path_points: int = Field(ge=1)
    returned_path_points: int = Field(ge=1)
    series: list[CurrentExperimentResultSeriesPoint] = Field(min_length=1)


class CurrentExperimentResultResponse(ApiModel):
    context: ApiContext
    quality: QualitySummary
    contract_version: Literal["0.24.0"] = "0.24.0"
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
