"""Adapt completed framework evidence to the existing immutable Product boundary."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal, Self, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field, model_validator

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.product.persistence import (
    ProductAssetSelectionIdentity,
    ProductDefinitionSeed,
    ProductResearchEvidence,
    ProductResearchEvidencePartition,
    ProductVersionIdentity,
    _StrictProductModel,
)
from style_rotation.product.promotion import (
    _COST_PROFILES,
    ProductPromotionError,
    ProductPromotionResult,
    ProductPromotionService,
    _frame_records,
    _jsonable,
    _PreparedPromotion,
    _research_quality_document,
    _source_warning_codes,
)

if TYPE_CHECKING:
    from style_rotation.experiment.framework_session import FrameworkSessionService


class FrameworkPromotionRequest(_StrictProductModel):
    definition: ProductDefinitionSeed
    source_result_id: UUID
    user_confirmation: Literal[True]
    predecessor_archive_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    predecessor_product_key: str | None = None
    predecessor_version_id: UUID | None = None
    predecessor_archive_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    substitution_note: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_predecessor(self) -> Self:
        fields = (
            self.predecessor_archive_id,
            self.predecessor_product_key,
            self.predecessor_version_id,
            self.predecessor_archive_sha256,
        )
        if any(v is not None for v in fields) and not all(v is not None for v in fields):
            raise ValueError("predecessor_requires_archive_product_version_and_hash")
        return self


def production_selection(
    selection: FrameworkExperimentSelection | FactorExperimentSelection,
) -> FrameworkExperimentSelection | FactorExperimentSelection:
    """Map each explicit source independently using the existing production lane registry."""
    channels = {
        lane.research_source_channel: lane.activation_channel for lane in PRODUCTION_LANES.values()
    }
    doc = selection.model_dump(mode="json")
    bindings = [
        doc["investment"],
        *(s for b in doc["branches"] for s in b["signals"].get("sources", [])),
    ]
    for binding in bindings:
        channel = binding["activation_channel"]
        if channel not in channels:
            raise ProductPromotionError(f"framework_production_source_unavailable:{channel}")
        binding["activation_channel"] = channels[channel]
    return type(selection).model_validate(doc)


def promote_framework(
    service: ProductPromotionService,
    sessions: FrameworkSessionService,
    task_id: UUID,
    request: FrameworkPromotionRequest,
    *,
    actor: str,
) -> ProductPromotionResult:
    if request.predecessor_archive_id is not None:
        import zipfile

        from style_rotation.product.archive import ProductArchiveService

        archive = ProductArchiveService(service._engine, product_root=service._product_root)
        receipt = archive.verify(request.predecessor_archive_id)
        if receipt.archive_sha256 != request.predecessor_archive_sha256:
            raise ProductPromotionError("predecessor_archive_hash_differs")
        with zipfile.ZipFile(archive.path(request.predecessor_archive_id)) as payload:
            metadata = json.loads(payload.read("metadata.json"))
        definition_ids = {
            d["product_definition_id"]
            for d in metadata["product.product_definition"]
            if d["product_key"] == request.predecessor_product_key
        }
        if not any(
            v["product_definition_id"] in definition_ids
            and v["product_version_id"] == str(request.predecessor_version_id)
            for v in metadata["product.product_version"]
        ):
            raise ProductPromotionError("predecessor_version_not_in_verified_archive")
    # Pin all in-memory references under the owner lock; a simultaneous release cannot
    # replace the submission while its durable evidence is being collected.
    with sessions.lock:
        task = sessions.get(task_id, actor=actor)
        if (
            task.status != "completed"
            or not task.product_promotion_allowed
            or not request.user_confirmation
        ):
            raise ProductPromotionError("product_promotion_requires_complete_experiment")
        plan = sessions._plan(task.compiled_id, actor)
        result = sessions.scheduler.get(task_id).result
        if result is None:
            raise ProductPromotionError("product_promotion_requires_complete_experiment")
        selected = next(
            (
                p
                for p in result.backtests
                if p.request.experiment_run_id == request.source_result_id
            ),
            None,
        )
        if selected is None:
            raise ProductPromotionError("product_promotion_result_not_in_task")
        target = next(
            t for t in result.targets if t.plan.fingerprint == selected.target_plan.fingerprint
        )
        cohort = [
            p for p in result.backtests if p.target_plan.fingerprint == target.plan.fingerprint
        ]
        if len(cohort) != 2 or {p.request.cost_profile_key for p in cohort} != set(_COST_PROFILES):
            raise ProductPromotionError("product_promotion_requires_both_cost_profiles")
        evaluations = {e.backtest_result_id: e for e in result.evaluations}
        evidence_payloads = {
            f"complete-{p.request.cost_profile_key}.json": sessions.evidence(
                task_id, p.request.experiment_run_id, actor=actor, include_provenance=False
            ).model_dump(mode="json")
            for p in cohort
        }
        import hashlib

        common_payload = json.dumps(
            sessions.common_evidence(task_id, actor=actor),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        common_hash = hashlib.sha256(common_payload).hexdigest()
        for doc in evidence_payloads.values():
            doc.pop("provenance", None)
            doc["provenance_ref"] = dict(
                schema="framework_provenance.v2",
                path="common-provenance.json",
                sha256=common_hash,
                bytes=len(common_payload),
            )
        research = plan.draft.selection.model_dump(mode="json")
        for branch in research["branches"]:
            branch["frequencies"] = [
                target.cross_sectional_frequency
                if branch["framework"] == "cross_sectional"
                else target.timing_frequency
            ]
        selected_research = type(plan.draft.selection).model_validate(research)
        owned = isinstance(selected_research, FactorExperimentSelection)
        production = production_selection(selected_research)
        context = plan.resolved.investment
        contexts = {
            c.run_context_id: c
            for c in [
                context,
                *plan.owned_contexts,
                *(s.context for b in plan.resolved.branches for s in b.sources),
            ]
        }
        attachments = {
            name: (
                json.dumps(
                    doc, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
                )
                + "\n"
            ).encode("utf-8")
            for name, doc in evidence_payloads.items()
        }
        attachments["common-provenance.json"] = common_payload
        # Preserve supervised model documents as immutable research evidence.
        model_document = _jsonable(
            {
                key: {"request": value.request, "folds": value.folds, "states": value.fitted_states}
                for key, value in result.trained_models.items()
            }
        )
        attachments["models.json"] = json.dumps(
            model_document, ensure_ascii=False, allow_nan=False, sort_keys=True
        ).encode("utf-8")
        import hashlib

        attachment_hashes = {
            name: hashlib.sha256(payload).hexdigest() for name, payload in attachments.items()
        }
        signal_fingerprints = sorted(
            {
                view.signal_fingerprint
                for b in plan.resolved.branches
                for source in b.sources
                for view in source.signal_views
            }
        )
        if owned:
            signal_fingerprints = sorted(
                {
                    sha256_hexdigest(f.model_dump(mode="json"))
                    for b in selected_research.branches
                    for f in b.signals.factors
                }
            )
        from style_rotation.factor.library_catalog import load_factor_registry

        catalog = load_factor_registry().catalog
        catalog_definitions = (
            {e.factor_id: e.formula_definition_id for e in catalog.entries} if catalog else {}
        )
        configuration = {
            "schema": "migratory_bird.product_framework_configuration.v0.26"
            if owned
            else "migratory_bird.product_framework_configuration.v0.25",
            "framework_selection": production.model_dump(mode="json"),
            "research_framework_selection": selected_research.model_dump(mode="json"),
            "submitted_configuration": plan.draft.model_dump(mode="json"),
            "maximum_signal_age_days": plan.draft.maximum_signal_age_days,
            "source_target_fingerprint": target.plan.fingerprint,
            "factor_definition_ids": sorted(
                {
                    catalog_definitions[f.factor_id] if hasattr(f, "factor_id") else f.definition_id
                    for b in selected_research.branches
                    for f in b.signals.factors
                }
            ),
            "input_contexts": [c.identity_document() for c in contexts.values()],
            "complete_evidence_files": attachment_hashes,
            "predecessor": {
                "archive_id": request.predecessor_archive_id,
                "product_key": request.predecessor_product_key,
                "product_version_id": str(request.predecessor_version_id)
                if request.predecessor_version_id
                else None,
                "archive_sha256": request.predecessor_archive_sha256,
            },
            "substitution_note": request.substitution_note,
        }
        configuration = json.loads(json.dumps(configuration, default=str))
    environment = current_research_method_registry().market_environment(
        context.market_execution_environment_key
    )
    if environment.benchmark_subject_security_key is None:
        raise ProductPromotionError("product_promotion_benchmark_identity_is_absent")
    paths = {p.request.cost_profile_key: p.daily_path.copy() for p in cohort}
    grids = [tuple(frame.session_date) for frame in paths.values()]
    if grids[0] != grids[1]:
        raise ProductPromotionError("product_promotion_cost_grids_differ")
    start, end = grids[0][0], grids[0][-1]
    frequencies = {b.frequencies[0] for b in selected_research.branches}
    schedule = next(iter(frequencies)) if len(frequencies) == 1 else "daily"
    # A composite publication uses the union of both calendars, explicitly preserved
    # in framework_selection; daily here denotes checking that union each session.
    metrics: dict[str, object] = {
        p.request.cost_profile_key: {
            "evaluation_id": str(evaluations[p.result_id].evaluation_id),
            "evaluation_fingerprint": evaluations[p.result_id].evaluation_fingerprint,
            "quality_status": evaluations[p.result_id].quality_status,
            "rows": _frame_records(evaluations[p.result_id].metrics),
        }
        for p in cohort
    }
    windows: dict[str, object] = {
        p.request.cost_profile_key: _frame_records(evaluations[p.result_id].windows) for p in cohort
    }
    warnings = {"framework_research_representativeness_not_enforced"}
    for row in target.trace.to_dict("records"):
        codes = row.get("selection_warnings")
        # Non-selection dates share the daily trace and pandas represents their
        # absent warning collection as NaN. Keep actual selection warnings intact.
        if codes is None or (isinstance(codes, float) and math.isnan(codes)):
            continue
        if not isinstance(codes, (list, tuple)):
            raise ProductPromotionError("framework_selection_warnings_invalid")
        warnings.update(str(code) for code in codes)
    if len(context.available_security_sids) < 4:
        warnings.add("research_small_investment_pool")
    for item in cohort:
        if (item.daily_path.frozen_position_count > 0).any():
            warnings.add("research_frozen_positions")
        if (item.daily_path.execution_shortfall_count > 0).any():
            warnings.add("research_execution_shortfall")
    if request.substitution_note:
        warnings.add("research_factor_substitution")
    with service._engine.connect() as connection:
        lineage = {
            c.run_context_id: _research_quality_document(
                connection,
                quality_gate_id=c.quality_gate_id,
                dataset_revision_ids={d.dataset_revision_id for d in c.dataset_bindings},
            )
            for c in contexts.values()
        }
    warnings.update(_source_warning_codes(lineage))
    evidence = ProductResearchEvidence(
        source_experiment_identity=f"experiment-task:{task_id}:cohort:{target.plan.fingerprint}",
        source_plan_fingerprint=plan.compiled.fingerprint,
        decision_schedule_key=schedule,
        market_execution_environment_key=context.market_execution_environment_key,
        benchmark_policy_key=environment.benchmark_policy_key,
        benchmark_subject_security_key=environment.benchmark_subject_security_key,
        benchmark_dataset_revision_id=context.binding(
            environment.benchmark_dataset_role
        ).dataset_revision_id,
        coverage_start=start,
        coverage_end=end,
        manifest_uri="pending/manifest.json",
        manifest_hash="0" * 64,
        resolved_configuration=configuration,
        metrics_document=metrics,
        evaluation_windows=windows,
        lineage_document=json.loads(json.dumps(_jsonable(lineage))),
        warning_codes=tuple(sorted(warnings)),
        partitions=tuple(
            ProductResearchEvidencePartition(
                cost_profile_key=cast(
                    Literal["standard_10bps_per_side", "stress_20bps_per_side"], cost
                ),
                object_uri=f"pending/{cost}.parquet",
                payload_hash="0" * 64,
                row_count=len(paths[cost]),
                coverage_start=start,
                coverage_end=end,
            )
            for cost in _COST_PROFILES
        ),
        promoted_at=datetime.now(UTC),
    )
    selection = ProductAssetSelectionIdentity(
        mode=context.asset_selection_mode,
        security_sids=context.available_security_sids
        if context.asset_selection_mode == "subset"
        else (),
    )
    version = ProductVersionIdentity(
        stable_product_key=request.definition.product_key,
        contract_release_sha256=context.contract_release_sha256,
        product_research_evidence_fingerprint=evidence.evidence_fingerprint,
        research_asset_pool_revision_id=context.asset_pool_revision_id,
        factor_definition_ids=tuple(configuration["factor_definition_ids"]),
        signal_transformation_fingerprints=tuple(signal_fingerprints),
        model_family_and_preset_keys=tuple(
            sorted(
                {
                    (
                        f"model/{b.signals.model.family_key}/"
                        f"{b.signals.model.training_preset_key or 'deterministic'}"
                    )
                    for b in selected_research.branches
                }
            )
        ),
        strategy_and_defense_preset_keys=tuple(
            sorted(
                f"framework/{b.framework}/{sha256_hexdigest(b.model_dump(mode='json'))}"
                for b in selected_research.branches
            )
        ),
        decision_schedule_key=schedule,
        backtest_policy_key=environment.backtest_policy_key,
        market_execution_environment_key=context.market_execution_environment_key,
        benchmark_policy_key=environment.benchmark_policy_key,
        research_asset_selection_identity=selection,
        production_activation_channel=production.investment.activation_channel,
        production_asset_selection_identity=selection,
        resolved_configuration=configuration,
    )
    prepared = _PreparedPromotion(
        evidence,
        version,
        uuid5(
            NAMESPACE_URL,
            f"migratorybird:v0.24:product-definition:{request.definition.product_key}",
        ),
        uuid5(NAMESPACE_URL, f"migratorybird:v0.24:product-version:{version.semantic_fingerprint}"),
        uuid5(
            NAMESPACE_URL, f"migratorybird:v0.24:product-evidence:{version.semantic_fingerprint}"
        ),
    )
    prepared = service._materialize_evidence(prepared, paths, attachments=attachments)
    return service._persist(prepared, request.definition)
