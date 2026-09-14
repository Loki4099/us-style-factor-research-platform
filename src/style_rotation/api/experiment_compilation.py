"""HTTP mapping for the v0.24 browser-session experiment compiler."""

from __future__ import annotations

from style_rotation.api.schemas import (
    ApiContext,
    CurrentExperimentCompilationResponse,
    CurrentExperimentDraft,
    CurrentExperimentResolvedWindow,
    CurrentExperimentWindowChoice,
    CurrentExperimentWindowChoicesResponse,
    QualitySummary,
)
from style_rotation.experiment.compilation import (
    DraftAssetSelection,
    DraftModelSelection,
    DraftSignalSelection,
    DraftStrategySelection,
    DraftTimingSelection,
    ExperimentCompilation,
    ExperimentDraftSelection,
    ExperimentWindowChoice,
)


def experiment_draft_selection(value: CurrentExperimentDraft) -> ExperimentDraftSelection:
    return ExperimentDraftSelection(
        profile=value.profile,
        activation_channel=value.activation_channel,
        asset_selection=DraftAssetSelection(
            mode=value.asset_selection.mode,
            security_sids=tuple(value.asset_selection.security_sids),
        ),
        signals=tuple(
            DraftSignalSelection(
                selection_key=item.selection_key,
                definition_id=item.definition_id,
                transforms=tuple(item.transforms),
                broadcast_context=item.broadcast_context,
            )
            for item in value.signals
        ),
        models=tuple(
            DraftModelSelection(
                selection_key=item.selection_key,
                family_key=item.family_key,
                ordered_signal_selection_keys=tuple(item.ordered_signal_selection_keys),
                target_key=item.target_key,
                training_preset_key=item.training_preset_key,
                dimension_keys=tuple(item.dimension_keys),
            )
            for item in value.models
        ),
        strategies=tuple(
            DraftStrategySelection(
                selection_key=item.selection_key,
                model_selection_key=item.model_selection_key,
                strategy_variant_key=item.strategy_variant_key,
                strategy_preset_key=item.strategy_preset_key,
                schedules=tuple(item.schedules),
                research_mode=item.research_mode,
                defense_variant_key=item.defense_variant_key,
                timing=None
                if item.timing is None
                else DraftTimingSelection(**item.timing.model_dump()),
            )
            for item in value.strategies
        ),
    )


def experiment_window_choices_response(
    values: tuple[ExperimentWindowChoice, ...],
    *,
    context: ApiContext,
) -> CurrentExperimentWindowChoicesResponse:
    return CurrentExperimentWindowChoicesResponse(
        context=context,
        quality=QualitySummary(state="ok"),
        choices=[_window_choice(value) for value in values],
    )


def experiment_compilation_response(
    value: ExperimentCompilation,
    *,
    context: ApiContext,
) -> CurrentExperimentCompilationResponse:
    return CurrentExperimentCompilationResponse(
        context=context,
        quality=QualitySummary(state="ok"),
        compiled_experiment_id=value.compiled_experiment_id,
        plan_fingerprint=value.plan_fingerprint,
        compiled_at=value.compiled_at,
        window_choice_id=value.window_choice_id,
        asset_pool_revision_id=value.asset_pool_revision_id,
        market_execution_environment_key=value.market_execution_environment_key,
        signal_count=value.signal_count,
        model_count=value.model_count,
        branch_count=value.branch_count,
        schedule_keys=list(value.schedule_keys),
    )


def _window_choice(value: ExperimentWindowChoice) -> CurrentExperimentWindowChoice:
    return CurrentExperimentWindowChoice(
        choice_id=value.choice_id,
        policy_choice_key=value.policy_choice_key,
        label=value.label,
        is_default=value.is_default,
        asset_pool_revision_id=value.asset_pool_revision_id,
        asset_pool_release_fingerprint=value.asset_pool_release_fingerprint,
        asset_selection_mode=value.asset_selection_mode,
        eligibility_algorithm_key=value.eligibility_algorithm_key,
        selected_security_count=value.selected_security_count,
        required_factor_history_sessions=value.required_factor_history_sessions,
        required_model_readiness_sessions=value.required_model_readiness_sessions,
        minimum_strategy_population=value.minimum_strategy_population,
        required_start_population=value.required_start_population,
        active_start_population=value.active_start_population,
        factor_ready_start_population=value.factor_ready_start_population,
        expected_member_start_population=value.expected_member_start_population,
        minimum_member_coverage_ratio=value.minimum_member_coverage_ratio,
        minimum_factor_coverage_ratio=value.minimum_factor_coverage_ratio,
        history_dataset_roles=list(value.history_dataset_roles),
        result_dataset_roles=list(value.result_dataset_roles),
        history_coverage_start=value.history_coverage_start,
        result_coverage_start=value.result_coverage_start,
        configuration_coverage_end=value.configuration_coverage_end,
        window=CurrentExperimentResolvedWindow(**value.window.identity_document()),
    )


__all__ = [
    "experiment_compilation_response",
    "experiment_draft_selection",
    "experiment_window_choices_response",
]
