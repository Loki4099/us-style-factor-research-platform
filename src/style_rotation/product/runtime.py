"""Scheduled Product target-allocation publication on the shared v0.24 runtime."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, cast

if TYPE_CHECKING:
    from style_rotation.experiment.framework_session import FrameworkSessionService

import pandas as pd
from pydantic import TypeAdapter
from sqlalchemy import Engine, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshBoundary,
    ProductionCurrentRefreshError,
)
from style_rotation.experiment.compilation import (
    DraftAssetSelection,
    DraftModelSelection,
    DraftSignalSelection,
    DraftStrategySelection,
    ExperimentCompiler,
    ExperimentDraftSelection,
)
from style_rotation.experiment.run_context import RunContextService
from style_rotation.experiment.runtime import ExperimentBranchRequest, ExperimentPlan
from style_rotation.experiment.schedule import (
    DecisionSchedule,
    DecisionScheduleService,
    schedule_period_is_complete,
)
from style_rotation.factor.materialization import (
    FactorMaterializationService,
    load_factor_dataset,
)
from style_rotation.model.runtime import ModelRuntime, ModelRuntimeResult, ModelStateSummary
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import (
    ProductModelStateRecord,
    ProductRecommendationMember,
    ProductRecommendationRecord,
)
from style_rotation.signal.materialization import SignalMaterializationService
from style_rotation.signal.views import SignalTransformStep
from style_rotation.strategy.defense import (
    RelativeStrengthDefenseResult,
    build_relative_strength_defense,
)
from style_rotation.strategy.runtime import (
    StrategyRunRequest,
    StrategyRuntime,
    StrategyRuntimeResult,
)

_DEFINITION = V024_METADATA.tables["product.product_definition"]
_VERSION = V024_METADATA.tables["product.product_version"]
_EVIDENCE = V024_METADATA.tables["product.research_evidence"]
_DEPLOYMENT = V024_METADATA.tables["product.deployment"]
_MODEL_STATE = V024_METADATA.tables["product.model_state"]
_RECOMMENDATION = V024_METADATA.tables["product.recommendation"]
_MEMBER = V024_METADATA.tables["product.recommendation_member"]
_HEAD = V024_METADATA.tables["product.recommendation_head"]
_RUN = V024_METADATA.tables["ops.product_run"]

_TRANSFORMS = TypeAdapter(tuple[SignalTransformStep, ...])


class ProductRecommendationError(ValueError):
    """A Product cannot publish a complete production recommendation."""


@dataclass(frozen=True, slots=True)
class ProductRecommendationRunResult:
    product_key: str
    product_version_id: uuid.UUID
    product_run_id: uuid.UUID
    decision_session: date
    status: Literal["completed", "failed"]
    product_recommendation_id: uuid.UUID | None
    reused: bool
    warning_codes: tuple[str, ...] = ()
    failure_code: str | None = None


class ProductRecommendationBoundary(Protocol):
    def run_due(self, product_key: str) -> ProductRecommendationRunResult: ...


@dataclass(frozen=True, slots=True)
class _ProductBinding:
    product_key: str
    product_version_id: uuid.UUID
    semantic_fingerprint: str
    configuration: dict[str, object]
    warning_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ExecutedTarget:
    model: ModelRuntimeResult
    strategy: StrategyRuntimeResult
    schedule: DecisionSchedule
    defense: RelativeStrengthDefenseResult | None
    asset_pool_revision_id: uuid.UUID
    quality_gate_id: uuid.UUID
    input_revision_ids: tuple[uuid.UUID, ...]
    signal_transformation_fingerprint: str


class ProductRecommendationService:
    """Run one due Product through the canonical production target pipeline."""

    def __init__(
        self,
        engine: Engine,
        *,
        compiler: ExperimentCompiler,
        run_contexts: RunContextService,
        factors: FactorMaterializationService,
        signals: SignalMaterializationService,
        product_root: Path,
        production_refresh: ProductionCurrentRefreshBoundary | None = None,
        framework_sessions: FrameworkSessionService | None = None,
        unified_framework_inputs: bool = False,
    ) -> None:
        self._engine = engine
        self._compiler = compiler
        self._run_contexts = run_contexts
        self._factors = factors
        self._signals = signals
        self._product_root = product_root.resolve()
        self._production_refresh = production_refresh
        self._framework_sessions = framework_sessions
        if unified_framework_inputs and engine.url.database != "style_rotation_v030_candidate":
            raise ValueError("unified_product_inputs_require_candidate")
        self._unified_framework_inputs = unified_framework_inputs
        self._lock = threading.RLock()

    def active_product_keys(self) -> tuple[str, ...]:
        with self._engine.connect() as connection:
            return tuple(
                connection.execute(
                    select(_DEFINITION.c.product_key)
                    .join(
                        _DEPLOYMENT,
                        _DEPLOYMENT.c.product_definition_id == _DEFINITION.c.product_definition_id,
                    )
                    .where(_DEPLOYMENT.c.lifecycle_state == "active")
                    .order_by(_DEFINITION.c.product_key)
                ).scalars()
            )

    def run_due(
        self, product_key: str, *, expected_product_version_id: uuid.UUID | None = None
    ) -> ProductRecommendationRunResult:
        with self._lock:
            binding = self._binding(product_key)
            if (
                expected_product_version_id is not None
                and binding.product_version_id != expected_product_version_id
            ):
                raise ProductRecommendationError("product_active_version_differs_from_expected")
            if "framework_selection" in binding.configuration:
                from style_rotation.product.framework_recommendation import run_framework_due

                if self._engine.url.database == "style_rotation_v030_candidate":
                    from style_rotation.product.run_revision import product_execution

                    with product_execution(self._engine, binding) as owner:
                        self._run_owner = owner
                        try:
                            return run_framework_due(self, binding)
                        finally:
                            self._run_owner = None
                return run_framework_due(self, binding)
            from style_rotation.config.runtime_release import runtime_contract_release

            if runtime_contract_release().manifest.contract_version == "0.25.0":
                raise ProductRecommendationError(
                    "historical_product_requires_framework_redeployment"
                )
            selection = _draft_from_configuration(binding.configuration)
            if self._production_refresh is not None:
                try:
                    self._production_refresh.ensure_current(selection.activation_channel)
                except ProductionCurrentRefreshError as error:
                    raise ProductRecommendationError(str(error)) from error
            plan, _choice = self._compiler.build_plan(selection, target_only=True)
            self._validate_rotation_allowlist(plan, binding.configuration)
            decision_session = _product_due_decision_session(
                plan,
                activation_channel=selection.activation_channel,
            )
            asset_pool_revision_id = cast(
                uuid.UUID,
                plan.run_context_request.asset_pool_revision_id,
            )
            product_run_id, reused = self._start_run(
                binding,
                decision_session=decision_session,
                asset_pool_revision_id=asset_pool_revision_id,
            )
            if reused:
                return self._completed_result(binding, product_run_id, reused=True)
            try:
                target = self._execute(plan, decision_sessions=(decision_session,))
                if target.schedule.decisions[-1].decision_session != decision_session:
                    raise ProductRecommendationError(
                        "product_due_decision_differs_from_resolved_window"
                    )
                recommendation_id = self._publish(
                    binding,
                    product_run_id=product_run_id,
                    target=target,
                )
            except Exception as error:
                failure_code = _failure_code(error)
                self._fail_run(product_run_id, failure_code=failure_code, error=error)
                return ProductRecommendationRunResult(
                    product_key=binding.product_key,
                    product_version_id=binding.product_version_id,
                    product_run_id=product_run_id,
                    decision_session=decision_session,
                    status="failed",
                    product_recommendation_id=None,
                    reused=False,
                    warning_codes=binding.warning_codes,
                    failure_code=failure_code,
                )
            return ProductRecommendationRunResult(
                product_key=binding.product_key,
                product_version_id=binding.product_version_id,
                product_run_id=product_run_id,
                decision_session=decision_session,
                status="completed",
                product_recommendation_id=recommendation_id,
                reused=False,
                warning_codes=binding.warning_codes,
            )

    def run_history(
        self,
        product_key: str,
        *,
        expected_product_version_id: uuid.UUID,
        decision_sessions: tuple[date, ...],
    ) -> tuple[ProductRecommendationRunResult, ...]:
        """Publish exact missing historical decisions from one canonical causal run.

        Completed dates are reused. Missing dates outside an admitted window fail
        before any Product run starts. Stop on the first publication failure.
        """
        if not decision_sessions or tuple(sorted(set(decision_sessions))) != decision_sessions:
            raise ProductRecommendationError("product_history_sessions_are_not_ordered_unique")
        with self._lock:
            binding = self._binding(product_key)
            if binding.product_version_id != expected_product_version_id:
                raise ProductRecommendationError("product_active_version_differs_from_expected")
            if "rotation_parent" not in binding.configuration:
                raise ProductRecommendationError("product_history_requires_frozen_rotation_parent")
            selection = _draft_from_configuration(binding.configuration)
            if self._production_refresh is not None:
                self._production_refresh.ensure_current(selection.activation_channel)
            plan, _ = self._compiler.build_plan(
                selection,
                target_only=True,
                required_start_session=decision_sessions[0],
            )
            self._validate_rotation_allowlist(plan, binding.configuration)
            if decision_sessions[-1] > _product_due_decision_session(
                plan,
                activation_channel=selection.activation_channel,
            ):
                raise ProductRecommendationError("product_history_contains_future_decision")
            target = self._execute(plan, decision_sessions=decision_sessions)
            available = {point.decision_session for point in target.schedule.decisions}
            strategy_dates = {point.decision_session for point in target.strategy.decisions}
            if not set(decision_sessions) <= available & strategy_dates:
                raise ProductRecommendationError("product_history_decision_is_not_available")
            results: list[ProductRecommendationRunResult] = []
            for session in decision_sessions:
                # Do not continue publishing under a deployment changed during catch-up.
                if self._binding(product_key).product_version_id != binding.product_version_id:
                    raise ProductRecommendationError("product_active_version_differs_from_expected")
                run_id, reused = self._start_run(
                    binding,
                    decision_session=session,
                    asset_pool_revision_id=target.asset_pool_revision_id,
                )
                if reused:
                    results.append(self._completed_result(binding, run_id, reused=True))
                    continue
                try:
                    recommendation_id = self._publish(
                        binding, product_run_id=run_id, target=target, decision_session=session
                    )
                except Exception as error:
                    self._fail_run(run_id, failure_code=_failure_code(error), error=error)
                    results.append(
                        ProductRecommendationRunResult(
                            binding.product_key,
                            binding.product_version_id,
                            run_id,
                            session,
                            "failed",
                            None,
                            False,
                            binding.warning_codes,
                            _failure_code(error),
                        )
                    )
                    break
                results.append(
                    ProductRecommendationRunResult(
                        binding.product_key,
                        binding.product_version_id,
                        run_id,
                        session,
                        "completed",
                        recommendation_id,
                        False,
                        binding.warning_codes,
                    )
                )
            return tuple(results)

    def _binding(self, product_key: str) -> _ProductBinding:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(
                        _DEFINITION.c.product_key,
                        _VERSION.c.product_version_id,
                        _VERSION.c.semantic_fingerprint,
                        _VERSION.c.resolved_configuration,
                        _EVIDENCE.c.warning_codes,
                    )
                    .join(
                        _DEPLOYMENT,
                        _DEPLOYMENT.c.product_definition_id == _DEFINITION.c.product_definition_id,
                    )
                    .join(
                        _VERSION,
                        _VERSION.c.product_version_id == _DEPLOYMENT.c.deployed_product_version_id,
                    )
                    .join(
                        _EVIDENCE,
                        _EVIDENCE.c.product_version_id == _VERSION.c.product_version_id,
                    )
                    .where(
                        _DEFINITION.c.product_key == product_key,
                        _DEPLOYMENT.c.lifecycle_state == "active",
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise ProductRecommendationError("product_is_not_active")
        configuration = row["resolved_configuration"]
        if not isinstance(configuration, dict):
            raise ProductRecommendationError("product_configuration_is_invalid")
        if (
            self._engine.url.database == "style_rotation_v030_candidate"
            and "research_framework_selection" in configuration
        ):
            from style_rotation.data.investment_scope import ProductInvestmentScopes

            # Product scope must survive the temporary research session.
            ProductInvestmentScopes(self._engine).validate(row["product_version_id"])
        from style_rotation.product.execution_binding import execution_configuration

        configuration = execution_configuration(
            self._engine, row["product_version_id"], configuration
        )
        return _ProductBinding(
            product_key=str(row["product_key"]),
            product_version_id=cast(uuid.UUID, row["product_version_id"]),
            semantic_fingerprint=str(row["semantic_fingerprint"]),
            configuration=cast(dict[str, object], configuration),
            warning_codes=_canonical_strings(row["warning_codes"]),
        )

    def _execute(
        self, exact_plan: ExperimentPlan, *, decision_sessions: tuple[date, ...]
    ) -> _ExecutedTarget:
        context = self._run_contexts.resolve(exact_plan.run_context_request)
        inputs = self._run_contexts.load_required_inputs(context)
        required_factors = set(exact_plan.factor_request.definition_ids)
        branch = _one_semantic_branch(exact_plan)
        if branch.defense_variant_key != "none":
            required_factors.add(
                current_research_method_registry().defense_source_factor_definition_id(
                    branch.defense_variant_key
                )
            )
        factor_request = exact_plan.factor_request.__class__(
            definition_ids=tuple(sorted(required_factors)),
            materialization_start=exact_plan.factor_request.materialization_start,
            materialization_end=exact_plan.factor_request.materialization_end,
        )
        factor_result = self._factors.materialize(inputs, factor_request)
        bound_inputs = inputs.bind_factor_context(factor_result.context)
        signal_result = self._signals.materialize(
            factor_result,
            signal_views=exact_plan.signal_views,
        )
        if len(exact_plan.model_requests) != 1:
            raise ProductRecommendationError("product_requires_exactly_one_model")
        model = ModelRuntime().run(
            bound_inputs,
            signal_result,
            exact_plan.model_requests[0],
        )
        schedules = DecisionScheduleService()
        schedule = schedules.build_product_target(
            bound_inputs,
            schedule_key=branch.schedule_key,
        )
        defense: RelativeStrengthDefenseResult | None = None
        if branch.defense_variant_key != "none":
            weekly = (
                schedule
                if schedule.schedule_key == "weekly"
                else schedules.build_product_target(bound_inputs, schedule_key="weekly")
            )
            source_factor = current_research_method_registry().defense_source_factor_definition_id(
                branch.defense_variant_key
            )
            defense = build_relative_strength_defense(
                load_factor_dataset(factor_result, "factor_context_value_daily"),
                weekly,
                defense_variant_key=branch.defense_variant_key,
                source_factor_definition_id=source_factor,
                source_factor_materialization_id=factor_result.materialization_id,
            )
        # Preserve the full model training axis; allocate only requested publication dates.
        schedule = _publication_schedule(schedule, decision_sessions)
        strategy = StrategyRuntime().build_targets(
            bound_inputs.context,
            model,
            schedule,
            StrategyRunRequest(
                cell_request_id=branch.cell_request_id,
                strategy_member_id=branch.strategy_member_id,
                model_member_id=branch.model_member_id,
                variant_key=branch.strategy_variant_key,
                preset_key=branch.strategy_preset_key,
                research_mode=branch.research_mode,
                defense_variant_key=branch.defense_variant_key,
            ),
        )
        input_ids = {item.dataset_revision_id for item in bound_inputs.context.dataset_bindings}
        input_ids.update(factor_result.dataset_revision_ids)
        return _ExecutedTarget(
            model=model,
            strategy=strategy,
            schedule=schedule,
            defense=defense,
            asset_pool_revision_id=bound_inputs.context.asset_pool_revision_id,
            quality_gate_id=bound_inputs.context.quality_gate_id,
            input_revision_ids=tuple(sorted(input_ids, key=str)),
            signal_transformation_fingerprint=sha256_hexdigest(
                tuple(item.signal_fingerprint for item in exact_plan.signal_views)
            ),
        )

    def _validate_rotation_allowlist(
        self, plan: ExperimentPlan, configuration: dict[str, object]
    ) -> None:
        frozen = configuration.get("rotation_parent")
        if not isinstance(frozen, dict) or frozen.get("asset_selection_mode") != "all_pool":
            return
        context = self._run_contexts.resolve(plan.run_context_request)
        keys = {
            state.security_key
            for state in context.security_asset_states
            if state.security_sid in context.available_security_sids
        }
        if keys != set(cast(list[str], frozen.get("security_allowlist", []))):
            raise ProductRecommendationError("rotation_parent_frozen_pool_changed")

    def _start_run(
        self,
        binding: _ProductBinding,
        *,
        decision_session: date,
        asset_pool_revision_id: uuid.UUID,
        input_document: dict[str, object] | None = None,
    ) -> tuple[uuid.UUID, bool]:
        if input_document is not None:
            from style_rotation.product.run_revision import start_revision

            return start_revision(
                self._engine,
                binding,
                decision_session=decision_session,
                asset_pool_revision_id=asset_pool_revision_id,
                input_document=input_document,
                lease_owner=getattr(self, "_run_owner", None),
            )
        fingerprint = sha256_hexdigest(
            {
                "schema": "migratory_bird.product_run.v0.24",
                "product_version_id": binding.product_version_id,
                "decision_session": decision_session,
                "asset_pool_revision_id": asset_pool_revision_id,
            }
        )
        run_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:product-run:{fingerprint}",
        )
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    select(_RUN)
                    .where(
                        _RUN.c.product_version_id == binding.product_version_id,
                        _RUN.c.decision_session == decision_session,
                        *(
                            [text("input_document IS NULL")]
                            if self._engine.url.database == "style_rotation_v030_candidate"
                            else []
                        ),
                    )
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None and existing["status"] == "completed":
                return cast(uuid.UUID, existing["product_run_id"]), True
            if existing is not None and existing["status"] == "running":
                raise ProductRecommendationError("product_recommendation_run_is_already_active")
            if existing is None:
                connection.execute(
                    insert(_RUN).values(
                        product_run_id=run_id,
                        product_version_id=binding.product_version_id,
                        decision_session=decision_session,
                        run_fingerprint=fingerprint,
                        status="running",
                        requested_at=now,
                        started_at=now,
                        asset_pool_revision_id=asset_pool_revision_id,
                        attempt_count=1,
                        fencing_token=1,
                        warning_codes=list(binding.warning_codes),
                    )
                )
            else:
                run_id = cast(uuid.UUID, existing["product_run_id"])
                connection.execute(
                    update(_RUN)
                    .where(_RUN.c.product_run_id == run_id)
                    .values(
                        status="running",
                        requested_at=now,
                        started_at=now,
                        finished_at=None,
                        asset_pool_revision_id=asset_pool_revision_id,
                        product_recommendation_id=None,
                        attempt_count=int(cast(int, existing["attempt_count"])) + 1,
                        fencing_token=int(cast(int, existing["fencing_token"])) + 1,
                        failure_code=None,
                        failure_document=None,
                        warning_codes=list(binding.warning_codes),
                    )
                )
        return run_id, False

    def _publish(
        self,
        binding: _ProductBinding,
        *,
        product_run_id: uuid.UUID,
        target: _ExecutedTarget,
        decision_session: date | None = None,
    ) -> uuid.UUID:
        selected_session = decision_session or target.strategy.decisions[-1].decision_session
        decisions = [
            item for item in target.strategy.decisions if item.decision_session == selected_session
        ]
        points = [
            item for item in target.schedule.decisions if item.decision_session == selected_session
        ]
        if len(decisions) != 1 or len(points) != 1:
            raise ProductRecommendationError("product_history_decision_is_not_available")
        decision, point = decisions[0], points[0]
        if decision.decision_session != point.decision_session:
            raise ProductRecommendationError("product_strategy_schedule_is_not_aligned")
        score_rows = target.model.scores.loc[
            pd.to_datetime(target.model.scores["session_date"]).dt.date.eq(
                decision.decision_session
            )
        ].copy()
        if score_rows.empty:
            raise ProductRecommendationError("product_latest_score_population_is_empty")
        score_rows["security_sid"] = score_rows["security_sid"].astype(str)
        candidate_by_sid = {str(item.security_sid): item for item in decision.candidates}
        position_by_sid = {str(item.security_sid): item for item in decision.positions}
        risk_budget = _latest_risk_budget(target.defense, decision.decision_session)
        members: list[ProductRecommendationMember] = []
        for row in score_rows.sort_values("security_sid", kind="mergesort").to_dict("records"):
            sid = uuid.UUID(str(row["security_sid"]))
            key = str(sid)
            candidate = candidate_by_sid.get(key)
            position = position_by_sid.get(key)
            raw_score = row.get("score")
            score = None if pd.isna(raw_score) else float(cast(float, raw_score))
            missing = row.get("missing_reason")
            members.append(
                ProductRecommendationMember(
                    member_role="risk",
                    member_key=f"risk:{key}",
                    security_sid=sid,
                    rank=None if candidate is None else candidate.rank,
                    score=score,
                    selected=position is not None,
                    retained_by_buffer=(
                        False if candidate is None else candidate.retained_by_buffer
                    ),
                    target_weight=(
                        0.0 if position is None else float(position.target_weight) * risk_budget
                    ),
                    missing_reason=(None if pd.isna(missing) else str(missing)),
                )
            )
        reserve_weight = 1.0 - sum(item.target_weight for item in members)
        if reserve_weight < -1e-12:
            raise ProductRecommendationError("product_target_weights_exceed_one")
        members.append(
            ProductRecommendationMember(
                member_role="reserve",
                member_key="reserve:cash",
                reserve_balance_key="constant_nav_one_v1",
                selected=reserve_weight > 1e-12,
                retained_by_buffer=False,
                target_weight=max(0.0, reserve_weight),
            )
        )
        ordered_members = tuple(
            sorted(members, key=lambda item: (item.member_role, item.member_key))
        )
        known_at = _known_at(score_rows["known_at"].max())
        state = _model_state_for_decision(target.model, score_rows)
        model_state_record = (
            None
            if state is None
            else self._model_state_record(
                binding,
                target=target,
                state=state,
                cutoff_at=point.cutoff_at,
                known_at=known_at,
                decision_session=decision.decision_session,
            )
        )
        model_state_id = (
            None
            if model_state_record is None
            else uuid.uuid5(
                uuid.NAMESPACE_URL,
                "migratorybird:v0.24:product-model-state:"
                f"{model_state_record.model_state_fingerprint}",
            )
        )
        recommendation = ProductRecommendationRecord(
            product_version_id=binding.product_version_id,
            decision_session=decision.decision_session,
            decision_cutoff_at=point.cutoff_at,
            data_known_at=known_at,
            published_at=datetime.now(UTC),
            effective_session=decision.execution_session,
            asset_pool_revision_id=target.asset_pool_revision_id,
            quality_gate_id=target.quality_gate_id,
            schedule_id=target.schedule.schedule_id,
            signal_transformation_fingerprint=(target.signal_transformation_fingerprint),
            product_model_state_id=model_state_id,
            strategy_identity=target.strategy.target_fingerprint,
            warning_codes=binding.warning_codes,
            members=ordered_members,
        )
        return self._persist_recommendation(
            binding,
            product_run_id=product_run_id,
            recommendation=recommendation,
            model_states=() if model_state_record is None else (model_state_record,),
        )

    def _persist_recommendation(
        self,
        binding: _ProductBinding,
        *,
        product_run_id: uuid.UUID,
        recommendation: ProductRecommendationRecord,
        model_states: tuple[ProductModelStateRecord, ...] = (),
    ) -> uuid.UUID:
        recommendation_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            "migratorybird:v0.24:product-recommendation:"
            f"{recommendation.recommendation_fingerprint}",
        )
        with self._engine.begin() as connection:
            candidate = self._engine.url.database == "style_rotation_v030_candidate"
            if candidate:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    dict(key=f"product-publish:{binding.product_version_id}"),
                )
            for model_state_record in model_states:
                model_state_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"migratorybird:v0.24:product-model-state:{model_state_record.model_state_fingerprint}",
                )
                document = model_state_record.model_dump(mode="json")
                connection.execute(
                    postgresql_insert(_MODEL_STATE)
                    .values(
                        product_model_state_id=model_state_id,
                        model_state_fingerprint=model_state_record.model_state_fingerprint,
                        **document,
                    )
                    .on_conflict_do_nothing(index_elements=[_MODEL_STATE.c.model_state_fingerprint])
                )
            recommendation_document = recommendation.model_dump(mode="json")
            member_documents = cast(
                list[dict[str, object]],
                recommendation_document.pop("members"),
            )
            inserted = connection.execute(
                postgresql_insert(_RECOMMENDATION)
                .values(
                    product_recommendation_id=recommendation_id,
                    recommendation_fingerprint=recommendation.recommendation_fingerprint,
                    **recommendation_document,
                )
                .on_conflict_do_nothing(
                    index_elements=[_RECOMMENDATION.c.recommendation_fingerprint]
                )
                .returning(_RECOMMENDATION.c.product_recommendation_id)
            ).scalar_one_or_none()
            # psycopg may report rowcount=-1; use explicit RETURNING to tell a
            # new immutable recommendation from an already published one.
            if inserted is not None:
                connection.execute(
                    insert(_MEMBER),
                    [
                        {
                            "product_recommendation_id": recommendation_id,
                            **item,
                        }
                        for item in member_documents
                    ],
                )
            head = (
                connection.execute(
                    select(_HEAD)
                    .where(_HEAD.c.product_version_id == binding.product_version_id)
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            revision = False
            if candidate:
                from style_rotation.product.run_revision import require_revision_base

                revision = require_revision_base(
                    connection,
                    product_run_id,
                    head["product_recommendation_id"] if head is not None else None,
                    lease_owner=getattr(self, "_run_owner", None),
                )
            now = datetime.now(UTC)
            if head is None:
                connection.execute(
                    insert(_HEAD).values(
                        product_version_id=binding.product_version_id,
                        product_recommendation_id=recommendation_id,
                        generation=1,
                        activated_at=now,
                    )
                )
            elif head["product_recommendation_id"] != recommendation_id:
                current_session = connection.execute(
                    select(_RECOMMENDATION.c.decision_session).where(
                        _RECOMMENDATION.c.product_recommendation_id
                        == head["product_recommendation_id"]
                    )
                ).scalar_one()
                if recommendation.decision_session == current_session and not revision:
                    raise ProductRecommendationError(
                        "product_same_session_recommendation_conflicts"
                    )
                if recommendation.decision_session > current_session or (
                    revision and recommendation.decision_session == current_session
                ):
                    connection.execute(
                        update(_HEAD)
                        .where(_HEAD.c.product_version_id == binding.product_version_id)
                        .values(
                            product_recommendation_id=recommendation_id,
                            generation=int(cast(int, head["generation"])) + 1,
                            activated_at=now,
                        )
                    )
            connection.execute(
                update(_RUN)
                .where(_RUN.c.product_run_id == product_run_id)
                .values(
                    status="completed",
                    finished_at=now,
                    product_recommendation_id=recommendation_id,
                    warning_codes=list(binding.warning_codes),
                )
            )
        return recommendation_id

    def _model_state_record(
        self,
        binding: _ProductBinding,
        *,
        target: _ExecutedTarget,
        state: ModelStateSummary,
        cutoff_at: datetime,
        known_at: datetime,
        decision_session: date | None = None,
    ) -> ProductModelStateRecord:
        return self._write_model_state(
            binding,
            model=target.model,
            state=state,
            cutoff_at=cutoff_at,
            known_at=known_at,
            decision_session=decision_session or target.strategy.decisions[-1].decision_session,
            input_revision_ids=target.input_revision_ids,
            asset_pool_revision_id=target.asset_pool_revision_id,
        )

    def _write_model_state(
        self,
        binding: _ProductBinding,
        *,
        model: ModelRuntimeResult,
        state: ModelStateSummary,
        cutoff_at: datetime,
        known_at: datetime,
        decision_session: date,
        input_revision_ids: tuple[uuid.UUID, ...],
        asset_pool_revision_id: uuid.UUID,
    ) -> ProductModelStateRecord:
        fold = next(item for item in model.folds if item.fold_id == state.fold_id)
        payload = {
            "schema": "migratory_bird.product_model_state.v0.24",
            "model_family_key": model.request.family_key,
            "model_member_id": model.request.model_member_id,
            "training_preset_key": model.request.training_preset_key,
            "feature_schema_id": model.training_context.feature_schema_id,
            "feature_schema_fingerprint": state.feature_schema_fingerprint,
            "ordered_feature_names": model.request.ordered_signal_definition_ids,
            "adapter_key": state.adapter_key,
            "adapter_version": state.adapter_version,
            "model_document": state.model_document,
            "training_start": fold.train_sessions[0],
            "training_end": fold.train_sessions[-1],
            "decision_cutoff_at": cutoff_at,
            "input_revision_ids": input_revision_ids,
        }
        encoded = (
            json.dumps(
                payload,
                default=str,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
        payload_hash = __import__("hashlib").sha256(encoded).hexdigest()
        relative = (
            Path(binding.product_key)
            / binding.semantic_fingerprint
            / "model-states"
            / f"{payload_hash}.json"
        )
        destination = (self._product_root / relative).resolve()
        if not destination.is_relative_to(self._product_root):
            raise ProductRecommendationError("product_model_state_path_escapes_root")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            handle, temporary_name = tempfile.mkstemp(
                prefix=f".{payload_hash}.",
                dir=destination.parent,
            )
            try:
                with os.fdopen(handle, "wb") as temporary_handle:
                    temporary_handle.write(encoded)
                os.replace(temporary_name, destination)
            finally:
                temporary_path = Path(temporary_name)
                if temporary_path.exists():
                    temporary_path.unlink()
        return ProductModelStateRecord(
            product_version_id=binding.product_version_id,
            model_member_id=model.request.model_member_id,
            decision_session=decision_session,
            decision_cutoff_at=cutoff_at,
            known_at=known_at,
            feature_schema_id=model.training_context.feature_schema_id,
            training_start=fold.train_sessions[0],
            training_end=fold.train_sessions[-1],
            asset_pool_revision_id=asset_pool_revision_id,
            source_signal_dataset_id=model.training_context.source_signal_dataset_id,
            state_schema_version="v0.24.product_model_state.v1",
            state_payload_hash=payload_hash,
            state_payload_uri=relative.as_posix(),
            input_revision_ids=input_revision_ids,
            published_at=datetime.now(UTC),
        )

    def _fail_run(
        self,
        product_run_id: uuid.UUID,
        *,
        failure_code: str,
        error: Exception,
    ) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                update(_RUN)
                .where(
                    _RUN.c.product_run_id == product_run_id,
                    *(
                        [_RUN.c.lease_owner == self._run_owner]
                        if getattr(self, "_run_owner", None)
                        else []
                    ),
                )
                .values(
                    status="failed",
                    finished_at=datetime.now(UTC),
                    product_recommendation_id=None,
                    failure_code=failure_code,
                    failure_document={
                        "error_type": type(error).__name__,
                        "summary": str(error)[:1000],
                    },
                )
            )

    def _completed_result(
        self,
        binding: _ProductBinding,
        product_run_id: uuid.UUID,
        *,
        reused: bool,
    ) -> ProductRecommendationRunResult:
        with self._engine.connect() as connection:
            row = (
                connection.execute(select(_RUN).where(_RUN.c.product_run_id == product_run_id))
                .mappings()
                .one()
            )
        return ProductRecommendationRunResult(
            product_key=binding.product_key,
            product_version_id=binding.product_version_id,
            product_run_id=product_run_id,
            decision_session=cast(date, row["decision_session"]),
            status="completed",
            product_recommendation_id=cast(uuid.UUID, row["product_recommendation_id"]),
            reused=reused,
            warning_codes=_canonical_strings(row["warning_codes"]),
        )


class ProductRecommendationScheduler:
    """Small local poller; database identities make scans idempotent."""

    def __init__(
        self,
        service: ProductRecommendationService,
        *,
        poll_seconds: float = 300.0,
    ) -> None:
        if poll_seconds < 1:
            raise ValueError("product_scheduler_poll_seconds_must_be_positive")
        self._service = service
        self._poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name="migratorybird-v024-product-scheduler",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            for product_key in self._service.active_product_keys():
                if self._stop.is_set():
                    return
                try:
                    self._service.run_due(product_key)
                except Exception:
                    # Every started run records its own failure. A pre-run
                    # configuration failure is retried after the next poll.
                    continue
            self._stop.wait(self._poll_seconds)


def _draft_from_configuration(configuration: dict[str, object]) -> ExperimentDraftSelection:
    if "market_timing" in configuration:
        raise ProductRecommendationError("timing_product_requires_daily_timing_runtime")
    binding_rows = configuration.get("selected_signal_bindings")
    model_value = configuration.get("model_request")
    strategy_value = configuration.get("strategy_request")
    production_value = configuration.get("production_binding")
    if (
        not isinstance(binding_rows, list)
        or not binding_rows
        or not isinstance(model_value, dict)
        or not isinstance(strategy_value, dict)
        or not isinstance(production_value, dict)
    ):
        raise ProductRecommendationError("product_configuration_is_incomplete")
    signal_keys: dict[str, str] = {}
    signals: list[DraftSignalSelection] = []
    for index, raw in enumerate(binding_rows):
        if not isinstance(raw, dict):
            raise ProductRecommendationError("product_signal_binding_is_invalid")
        old_id = str(raw.get("signal_definition_id", ""))
        factor_id = str(raw.get("source_factor_definition_id", ""))
        transforms = _TRANSFORMS.validate_python(raw.get("ordered_transform_document"))
        selection_key = f"signal_{index}"
        signal_keys[old_id] = selection_key
        signals.append(
            DraftSignalSelection(
                selection_key=selection_key,
                definition_id=factor_id,
                transforms=transforms,
                broadcast_context=raw.get("axis") == "global_context",
            )
        )
    ordered_ids = model_value.get("ordered_signal_definition_ids")
    if not isinstance(ordered_ids, (list, tuple)):
        raise ProductRecommendationError("product_model_signal_order_is_absent")
    try:
        ordered_keys = tuple(signal_keys[str(item)] for item in ordered_ids)
    except KeyError as error:
        raise ProductRecommendationError("product_model_signal_binding_is_absent") from error
    model_key = "model_0"
    schedule_value = configuration.get("schedule")
    schedule_key = schedule_value.get("schedule_key") if isinstance(schedule_value, dict) else None
    asset_selection = production_value.get("asset_selection")
    activation_channel = production_value.get("activation_channel")
    if (
        schedule_key not in {"weekly", "monthly"}
        or not isinstance(asset_selection, dict)
        or not isinstance(activation_channel, str)
    ):
        raise ProductRecommendationError("product_production_binding_is_invalid")
    raw_sids = asset_selection.get("security_sids", ())
    if not isinstance(raw_sids, (list, tuple)):
        raise ProductRecommendationError("product_asset_selection_is_invalid")
    target_key = model_value.get("target_key")
    training_key = model_value.get("training_preset_key")
    dimensions = model_value.get("dimension_keys", ())
    if not isinstance(dimensions, (list, tuple)):
        raise ProductRecommendationError("product_model_dimensions_are_invalid")
    return ExperimentDraftSelection(
        profile="production_current",
        activation_channel=activation_channel,
        asset_selection=DraftAssetSelection(
            mode=cast(Literal["all_pool", "subset"], asset_selection.get("mode")),
            security_sids=tuple(sorted((uuid.UUID(str(item)) for item in raw_sids), key=str)),
        ),
        signals=tuple(signals),
        models=(
            DraftModelSelection(
                selection_key=model_key,
                family_key=str(model_value.get("family_key", "")),
                ordered_signal_selection_keys=ordered_keys,
                target_key=None if target_key is None else str(target_key),
                training_preset_key=(None if training_key is None else str(training_key)),
                dimension_keys=tuple(str(item) for item in dimensions),
            ),
        ),
        strategies=(
            DraftStrategySelection(
                selection_key="strategy_0",
                model_selection_key=model_key,
                strategy_variant_key=str(strategy_value.get("variant_key", "")),
                strategy_preset_key=str(strategy_value.get("preset_key", "")),
                schedules=(cast(Literal["weekly", "monthly"], schedule_key),),
                research_mode=cast(
                    Literal["formal", "exploratory"],
                    strategy_value.get("research_mode", "formal"),
                ),
                defense_variant_key=cast(
                    Literal["none", "rsp_spy63_relative_strength_defense"],
                    strategy_value.get("defense_variant_key", "none"),
                ),
            ),
        ),
    )


def _one_semantic_branch(plan: ExperimentPlan) -> ExperimentBranchRequest:
    unique: dict[tuple[object, ...], ExperimentBranchRequest] = {}
    for branch in plan.branches:
        key = (
            branch.model_member_id,
            branch.strategy_member_id,
            branch.schedule_key,
            branch.strategy_variant_key,
            branch.strategy_preset_key,
            branch.research_mode,
            branch.defense_variant_key,
        )
        unique.setdefault(key, branch)
    if len(unique) != 1:
        raise ProductRecommendationError("product_requires_one_strategy_schedule")
    return next(iter(unique.values()))


def _product_due_decision_session(
    plan: ExperimentPlan,
    *,
    activation_channel: str,
) -> date:
    branch = _one_semantic_branch(plan)
    matches = tuple(
        item for item in PRODUCTION_LANES.values() if item.activation_channel == activation_channel
    )
    if len(matches) != 1:
        raise ProductRecommendationError("product_production_lane_is_not_registered")
    window = plan.run_context_request.window
    completed = window.result_end_session
    # A shared compilation window can include weekly defense decisions for a
    # monthly parent. Its last_valid_decision_session is therefore only a bound,
    # not the parent's due date. Resolve completed periods of the parent itself.
    generator = (
        XSHGCalendarGenerator() if matches[0].market_key == "CN" else XNYSCalendarGenerator()
    )
    calendar = generator.generate(window.first_decision_session, completed + timedelta(days=14))
    sessions = tuple(item.session_date for item in calendar.sessions)
    due = tuple(
        session
        for session, following in zip(sessions, sessions[1:], strict=False)
        if session <= completed
        and schedule_period_is_complete(
            session, next_session=following, schedule_key=branch.schedule_key
        )
    )
    if not due:
        raise ProductRecommendationError("product_due_period_is_not_available")
    return due[-1]


def _model_state_for_decision(
    model: ModelRuntimeResult,
    rows: pd.DataFrame,
) -> ModelStateSummary | None:
    if not model.fitted_states:
        return None
    identifiers = tuple(sorted(set(rows["model_state_id"].astype(str))))
    if len(identifiers) != 1:
        raise ProductRecommendationError("product_decision_uses_multiple_model_states")
    state = next(
        (item for item in model.fitted_states if item.model_state_id == identifiers[0]),
        None,
    )
    if state is None:
        raise ProductRecommendationError("product_decision_model_state_is_absent")
    return state


def _latest_risk_budget(
    defense: RelativeStrengthDefenseResult | None,
    decision_session: date,
) -> float:
    if defense is None:
        return 1.0
    decisions = tuple(item for item in defense.decisions if item.signal_date <= decision_session)
    if not decisions:
        raise ProductRecommendationError("product_defense_decision_is_absent")
    return float(decisions[-1].target_risk_budget)


def _known_at(value: object) -> datetime:
    result = cast(datetime, pd.Timestamp(value).to_pydatetime())
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)


def _canonical_strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(sorted({str(item) for item in value if str(item).strip()}))


def _failure_code(error: Exception) -> str:
    value = str(error).split(":", 1)[0].strip().lower().replace(" ", "_")
    return value[:160] if value else type(error).__name__.lower()[:160]


__all__ = [
    "ProductRecommendationBoundary",
    "ProductRecommendationError",
    "ProductRecommendationRunResult",
    "ProductRecommendationScheduler",
    "ProductRecommendationService",
]


def _publication_schedule(
    schedule: DecisionSchedule, decision_sessions: tuple[date, ...]
) -> DecisionSchedule:
    if not decision_sessions or tuple(sorted(set(decision_sessions))) != decision_sessions:
        raise ProductRecommendationError("product_history_sessions_are_not_ordered_unique")
    selected = tuple(p for p in schedule.decisions if p.decision_session in decision_sessions)
    if tuple(p.decision_session for p in selected) != decision_sessions:
        raise ProductRecommendationError("product_history_decision_is_not_available")
    fingerprint = sha256_hexdigest(
        {
            "source_schedule_fingerprint": schedule.schedule_fingerprint,
            "publication_decision_sessions": decision_sessions,
        }
    )
    return replace(
        schedule,
        decisions=selected,
        schedule_fingerprint=fingerprint,
        schedule_id=uuid.uuid5(uuid.NAMESPACE_URL, f"product-publication:{fingerprint}"),
        reused=False,
    )
