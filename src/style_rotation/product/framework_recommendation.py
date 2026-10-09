"""Framework target preparation for the original Product run/publication lifecycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import pandas as pd

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
from style_rotation.experiment.factor_session import data_service, window_projection
from style_rotation.experiment.framework_runtime import prepare_framework_execution
from style_rotation.experiment.framework_session import FrameworkDraft
from style_rotation.product.persistence import (
    ProductRecommendationMember,
    ProductRecommendationRecord,
)
from style_rotation.product.runtime import (
    ProductRecommendationError,
    ProductRecommendationRunResult,
    _failure_code,
    _model_state_for_decision,
)
from style_rotation.runtime.task_policy import submit_measured
from style_rotation.strategy.framework_runtime import (
    _due,
    build_framework_targets,
    cross_sectional_eligible,
    daily_decision_calendar,
    eligible_subjects_on_session,
)

if TYPE_CHECKING:
    from style_rotation.product.runtime import ProductRecommendationService, _ProductBinding


def run_framework_due(
    service: ProductRecommendationService, binding: _ProductBinding
) -> ProductRecommendationRunResult:
    from style_rotation.product.validity import record_invalidations, require_valid_product
    from style_rotation.runtime.task_policy import CURRENT_GUARD, require_current

    require_current()

    record_invalidations(getattr(service, "_engine", None))
    require_valid_product(getattr(service, "_engine", None), binding.product_version_id)
    sessions = service._framework_sessions
    if sessions is None:
        raise ProductRecommendationError("framework_product_runtime_unavailable")
    document = binding.configuration["framework_selection"]
    selection = (
        FactorExperimentSelection.model_validate(document)
        if isinstance(document, dict)
        and document.get("schema_version") == "v0.26.framework_experiment.v1"
        else FrameworkExperimentSelection.model_validate(document)
    )
    owned = isinstance(selection, FactorExperimentSelection)
    if len(selection.frequency_pairs()) != 1:
        raise ProductRecommendationError("product_requires_one_frequency_combination")
    projection = (
        window_projection(
            sessions,
            selection,
            profile=(
                "research_backtest"
                if "execution_binding_fingerprint" in binding.configuration
                else "production_current"
            ),
        )
        if isinstance(selection, FactorExperimentSelection)
        else selection
    )
    channels = {
        projection.investment.activation_channel,
        *(s.activation_channel for b in projection.branches for s in b.signals.sources),
    }
    if service._production_refresh is not None and not getattr(
        service, "_unified_framework_inputs", False
    ):
        for channel in sorted(channels):
            service._production_refresh.ensure_current(channel)
    draft = FrameworkDraft(
        selection=selection,
        maximum_signal_age_days=int(cast(int, binding.configuration["maximum_signal_age_days"])),
    )
    engine = getattr(service, "_engine", None)
    candidate = engine is not None and engine.url.database == "style_rotation_v030_candidate"
    execution_profile = "production_current"
    use_unified = getattr(service, "_unified_framework_inputs", False)
    input_snapshot = None
    if candidate:
        from style_rotation.product.signal_inputs import signal_candidate_inputs as candidate_inputs

        input_snapshot = candidate_inputs(
            engine, unified=use_unified, configuration=binding.configuration
        )
        if use_unified:
            from style_rotation.product.signal_inputs import reusable_signal_run, signal_day

            reusable = reusable_signal_run(engine, binding.product_version_id, input_snapshot)
            if reusable is not None:
                return service._completed_result(binding, reusable, reused=True)
            # Signal preparation stops at its decision, valuation runs independently.
            draft = draft.model_copy(update={"end": signal_day(binding.configuration)})
    unified = None
    if use_unified:
        if not candidate:
            raise ProductRecommendationError("unified_product_inputs_require_candidate")
        from style_rotation.data.consumer_channels import canonical_selection
        from style_rotation.experiment.unified_inputs import resolve_unified_framework_inputs

        # Both consumers use the same complete admitted bundle. These channel
        # names are compatibility aliases, not distinct research/production facts.
        selection = type(selection).model_validate(
            canonical_selection(selection.model_dump(mode="json"))
        )
        draft = draft.model_copy(update={"selection": selection})
        execution_profile = "research_backtest"
        unified = resolve_unified_framework_inputs(sessions, draft, profile=execution_profile)
        window, context, resolved = unified.window, unified.context, unified.resolved
        owned_data = unified.owned_data
        unified.require_current(sessions)
    else:
        window, _, _ = sessions._resolve_window(draft, profile="production_current")
        resolved = (
            None
            if isinstance(selection, FactorExperimentSelection)
            else sessions.resolver.resolve(selection, window=window, profile="production_current")
        )
        context = (
            sessions.resolver.resolve_investment(
                selection.investment, window=window, profile="production_current"
            )
            if resolved is None
            else resolved.investment
        )
        owned_data = data_service(sessions) if owned else None
    if len(context.market_keys) != 1 or context.market_keys[0] not in {"US", "CN"}:
        raise ProductRecommendationError("framework_product_calendar_market_unsupported")
    generator = (
        XSHGCalendarGenerator() if context.market_keys[0] == "CN" else XNYSCalendarGenerator()
    )
    calendar = generator.generate(
        window.first_decision_session, window.result_end_session + timedelta(days=14)
    )
    days = tuple(item.session_date for item in calendar.sessions)
    following = dict(zip(days[:-1], days[1:], strict=True))
    due = [
        d
        for d, n in following.items()
        if d <= window.result_end_session
        and any(_due(d, n, b.frequencies[0]) for b in selection.branches)
    ]
    if not due:
        raise ProductRecommendationError("product_due_period_is_not_available")
    decision = due[-1]
    run_id, reused = service._start_run(
        binding,
        decision_session=decision,
        asset_pool_revision_id=context.asset_pool_revision_id,
        **(
            {
                "input_document": {
                    "catalog": input_snapshot,
                    "investment_context": context.run_context_id,
                    "resolved_sources": resolved.fingerprint if resolved is not None else None,
                    **({"unified": unified.document()} if unified is not None else {}),
                }
            }
            if candidate
            else {}
        ),
    )
    if reused:
        return service._completed_result(binding, run_id, reused=True)
    try:
        # Use the same serial lane as experiments; the publication endpoint never
        # invents a backtest or reads a disposable result as a live recommendation.
        guard = CURRENT_GUARD.get()

        def guarded_prepare(*args, **kwargs):
            if guard is not None and not guard():
                raise ValueError("task_inputs_superseded")
            return prepare_framework_execution(*args, **kwargs)

        prepared = submit_measured(
            sessions.lane,
            guarded_prepare,
            selection,
            window=window,
            resolver=sessions.resolver,
            contexts=sessions.contexts,
            factors=sessions.factors,
            signals=sessions.signals,
            maximum_signal_age=timedelta(days=draft.maximum_signal_age_days),
            resolved_inputs=resolved,
            owned_data=owned_data,
            **(
                {"owned_plan": unified.owned_plan, "input_snapshot": unified.snapshot}
                if unified is not None
                else {}
            ),
            profile=execution_profile,
        ).result()
        require_current()
        if (
            candidate
            and candidate_inputs(engine, unified=use_unified, configuration=binding.configuration)
            != input_snapshot
        ):
            raise ProductRecommendationError("framework_product_inputs_changed_during_run")
        if prepared.investment.context.asset_pool_revision_id != context.asset_pool_revision_id:
            raise ProductRecommendationError("framework_product_inputs_changed_during_run")
        if unified is not None:
            unified.require_current(sessions)
        target = build_framework_targets(
            selection,
            prepared.investment,
            prepared.scores,
            input_fingerprint=prepared.identity,
            next_execution_session=following[window.result_end_session],
        )[0]
        allocations = [d for d in target.plan.decisions if d.decision_session <= decision]
        if not allocations:
            raise ProductRecommendationError("framework_product_has_no_eligible_target")
        allocation = allocations[-1]
        calendar_frame = daily_decision_calendar(prepared.investment)
        cutoff = pd.Timestamp(
            calendar_frame.loc[calendar_frame.decision_id.eq(decision), "cutoff_at"].iloc[0]
        ).to_pydatetime()
        known = []
        for scores in prepared.scores.values():
            rows = scores.loc[scores.decision_id.le(decision) & scores.score.notna()]
            if rows.empty:
                raise ProductRecommendationError("framework_product_signal_unavailable")
            known.append(pd.Timestamp(rows.known_at.max()).to_pydatetime())
        known_at = max(known)
        if known_at > cutoff:
            raise ProductRecommendationError("framework_product_signal_after_cutoff")
        score_map = {}
        missing_reasons: dict[str, str] = {}
        population = eligible_subjects_on_session(
            prepared.investment, allocation.parent_decision_session
        )
        if "cross_sectional" in prepared.scores:
            scores = prepared.scores["cross_sectional"]
            rows = scores.loc[scores.decision_id.eq(allocation.parent_decision_session)]
            missing_reasons = {
                str(r.security_sid): (
                    str(r.missing_reason)
                    if pd.notna(getattr(r, "missing_reason", None))
                    else "score_unavailable"
                )
                for r in rows.itertuples()
                if pd.isna(r.score)
            }
            selectable = cross_sectional_eligible(
                prepared.investment, allocation.parent_decision_session, rows
            )
            missing_reasons.update(
                {sid: "factor_history_not_ready" for sid in population - selectable}
            )
            score_map = {
                str(r.security_sid): float(r.score)
                for r in rows.itertuples()
                if pd.notna(r.score) and str(r.security_sid) in selectable
            }
        weights = dict(allocation.target.asset_weights)
        base_row = target.trace.loc[
            target.trace.session_date.eq(allocation.parent_decision_session)
        ].iloc[0]
        base_weights = base_row.base_asset_weights
        positions = base_row.get("selected_positions", {})
        positions = positions if isinstance(positions, dict) else {}
        rank_map = {}
        if score_map:
            ranks = pd.Series(score_map).rank(method="min", ascending=False)
            rank_map = {sid: int(rank) for sid, rank in ranks.items()}
        members = [
            ProductRecommendationMember(
                member_role="risk",
                member_key=f"risk:{sid}",
                security_sid=UUID(sid),
                rank=rank_map.get(sid),
                score=score_map.get(sid),
                selected=sid in base_weights,
                retained_by_buffer=bool(positions.get(sid, {}).get("retained_by_buffer", False)),
                target_weight=float(weights.get(sid, 0)),
                missing_reason=(
                    missing_reasons.get(sid, "score_unavailable")
                    if "cross_sectional" in prepared.scores and sid not in score_map
                    else "not_selected_by_rank_or_buffer"
                    if "cross_sectional" in prepared.scores and sid not in base_weights
                    else None
                ),
            )
            for sid in sorted(population | set(base_weights))
        ]
        members.append(
            ProductRecommendationMember(
                member_role="reserve",
                member_key="reserve:cash",
                reserve_balance_key="constant_nav_one_v1",
                selected=allocation.target.cash_weight > 0,
                retained_by_buffer=False,
                target_weight=float(allocation.target.cash_weight),
            )
        )
        states = []
        for key, model in sorted(prepared.trained_models.items()):
            rows = model.scores.loc[pd.to_datetime(model.scores.session_date).dt.date.eq(decision)]
            if rows.empty:
                raise ProductRecommendationError(f"framework_product_model_state_unavailable:{key}")
            state = _model_state_for_decision(model, rows)
            if state is not None:
                input_contexts = (
                    (context, *prepared.factor_contexts)
                    if resolved is None
                    else (
                        context,
                        *(
                            s.context
                            for b in resolved.branches
                            if b.framework == key
                            for s in b.sources
                        ),
                    )
                )
                revisions = tuple(
                    sorted(
                        {
                            d.dataset_revision_id
                            for input_context in input_contexts
                            for d in input_context.dataset_bindings
                        },
                        key=str,
                    )
                )
                states.append(
                    service._write_model_state(
                        binding,
                        model=model,
                        state=state,
                        cutoff_at=cutoff,
                        known_at=known_at,
                        decision_session=decision,
                        input_revision_ids=revisions,
                        asset_pool_revision_id=context.asset_pool_revision_id,
                    )
                )
        model_id = (
            None
            if not states
            else uuid5(
                NAMESPACE_URL,
                f"migratorybird:v0.24:product-model-state:{states[0].model_state_fingerprint}",
            )
        )
        recommendation = ProductRecommendationRecord(
            product_version_id=binding.product_version_id,
            decision_session=decision,
            decision_cutoff_at=cutoff,
            data_known_at=known_at,
            published_at=datetime.now(UTC),
            effective_session=following[decision],
            asset_pool_revision_id=context.asset_pool_revision_id,
            quality_gate_id=context.quality_gate_id,
            schedule_id=uuid5(
                NAMESPACE_URL,
                sha256_hexdigest(
                    {"frequencies": selection.frequency_pairs(), "context": context.run_context_id}
                ),
            ),
            signal_transformation_fingerprint=prepared.identity,
            product_model_state_id=model_id,
            strategy_identity=target.plan.fingerprint,
            warning_codes=binding.warning_codes,
            members=tuple(sorted(members, key=lambda m: (m.member_role, m.member_key))),
        )
        if unified is not None:
            unified.require_current(sessions)
        require_current()
        recommendation_id = service._persist_recommendation(
            binding,
            product_run_id=run_id,
            recommendation=recommendation,
            model_states=tuple(states),
        )
    except Exception as error:
        code = _failure_code(error)
        service._fail_run(run_id, failure_code=code, error=error)
        return ProductRecommendationRunResult(
            binding.product_key,
            binding.product_version_id,
            run_id,
            decision,
            "failed",
            None,
            False,
            binding.warning_codes,
            code,
        )
    return ProductRecommendationRunResult(
        binding.product_key,
        binding.product_version_id,
        run_id,
        decision,
        "completed",
        recommendation_id,
        False,
        binding.warning_codes,
    )
