"""Promote one completed ephemeral experiment cohort into an immutable Product."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol, cast

import numpy as np
import pandas as pd
from pydantic import Field
from sqlalchemy import Connection, Engine, func, insert, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from style_rotation.catalog.products import current_product_registry
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.data.production import PRODUCTION_LANES, ProductionLaneDefinition
from style_rotation.experiment.runtime import (
    ExperimentCellResult,
    ExperimentPipelineResult,
    ExperimentTaskSnapshot,
)
from style_rotation.model.runtime import ModelRuntimeResult

if TYPE_CHECKING:
    from style_rotation.experiment.run_context import ResolvedRunInputs
    from style_rotation.factor.materialization import FactorMaterializationResult
    from style_rotation.product.rotation_promotion import (
        PreparedRotationPromotion,
        RotationPromotionRequest,
    )
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import (
    ProductAssetSelectionIdentity,
    ProductDefinitionSeed,
    ProductResearchEvidence,
    ProductResearchEvidencePartition,
    ProductVersionIdentity,
    _StrictProductModel,
)

_DEFINITION = V024_METADATA.tables["product.product_definition"]
_VERSION = V024_METADATA.tables["product.product_version"]
_EVIDENCE = V024_METADATA.tables["product.research_evidence"]
_PARTITION = V024_METADATA.tables["product.research_evidence_partition"]
_QUALITY_GATE = V024_METADATA.tables["data.quality_gate_assessment"]
_DATASET_REVISION = V024_METADATA.tables["data.dataset_revision"]
_DATASET_INPUT = V024_METADATA.tables["data.dataset_revision_input"]
_DATASET_QUALITY = V024_METADATA.tables["data.dataset_quality_assessment"]
_QUALIFIED_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]
_SOURCE_SNAPSHOT = V024_METADATA.tables["data.source_snapshot"]

_COST_PROFILES = (
    "standard_10bps_per_side",
    "stress_20bps_per_side",
)
_PATH_COLUMNS = (
    "session_date",
    "gross_nav",
    "net_nav",
    "benchmark_nav",
    "buy_notional_fraction",
    "sell_notional_fraction",
    "gross_traded_fraction",
    "one_way_turnover",
    "transaction_cost_fraction",
)
_RECONSTRUCTION_WARNINGS = frozenset(
    current_product_registry().promotion.recognized_reconstruction_warning_codes
)


class ProductPromotionError(ValueError):
    """A completed experiment cannot satisfy the frozen Product promotion contract."""


class ProductPromotionRequest(_StrictProductModel):
    definition: ProductDefinitionSeed
    source_experiment_run_id: uuid.UUID
    user_confirmation: Literal[True]


class ProductPromotionResult(_StrictProductModel):
    product_definition_id: uuid.UUID
    product_version_id: uuid.UUID
    product_research_evidence_id: uuid.UUID
    product_key: str
    version_number: int = Field(ge=1)
    product_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    warning_codes: tuple[str, ...] = ()
    reused: bool


class ProductPromotionBoundary(Protocol):
    def promote(
        self,
        snapshot: ExperimentTaskSnapshot,
        request: ProductPromotionRequest,
    ) -> ProductPromotionResult: ...


@dataclass(frozen=True, slots=True)
class _PreparedPromotion:
    evidence: ProductResearchEvidence
    version: ProductVersionIdentity
    product_definition_id: uuid.UUID
    product_version_id: uuid.UUID
    product_research_evidence_id: uuid.UUID


class ProductPromotionService:
    """Copy one exact schedule/cost cohort before the experiment session may expire."""

    def __init__(self, engine: Engine, *, product_root: Path) -> None:
        self._engine = engine
        self._product_root = product_root.resolve()

    def promote(
        self,
        snapshot: ExperimentTaskSnapshot,
        request: ProductPromotionRequest,
    ) -> ProductPromotionResult:
        return self._promote(snapshot, request, rotation=None)

    def promote_rotation(
        self,
        snapshot: ExperimentTaskSnapshot,
        request: ProductPromotionRequest,
        *,
        rotation: RotationPromotionRequest,
        inputs: ResolvedRunInputs,
        timing_factors: FactorMaterializationResult | None = None,
    ) -> ProductPromotionResult:
        """Explicit candidate entry; creates immutable versions, never deployments."""
        from style_rotation.product.rotation_promotion import prepare_rotation_promotion
        from style_rotation.product.timing_evidence import TimingEvidenceStore

        if not request.user_confirmation:
            raise ProductPromotionError("product_promotion_requires_user_confirmation")
        prepared = prepare_rotation_promotion(
            snapshot,
            source_run_id=request.source_experiment_run_id,
            product_key=request.definition.product_key,
            request=rotation,
            inputs=inputs,
            timing_factors=timing_factors,
            evidence_store=TimingEvidenceStore(self._product_root / "timing-evidence"),
        )
        return self._promote(snapshot, request, rotation=prepared)

    def _promote(
        self,
        snapshot: ExperimentTaskSnapshot,
        request: ProductPromotionRequest,
        *,
        rotation: PreparedRotationPromotion | None,
    ) -> ProductPromotionResult:
        if not request.user_confirmation:  # Literal[True] also protects non-Pydantic callers.
            raise ProductPromotionError("product_promotion_requires_user_confirmation")
        result = snapshot.result
        if (
            snapshot.status != "completed"
            or result is None
            or not snapshot.promotion_allowed
            or result.branch_failures
        ):
            raise ProductPromotionError("product_promotion_requires_complete_experiment")

        cohort = _resolve_cohort(result.cells, request.source_experiment_run_id)
        if rotation is None and any(item.timing is not None for item in cohort):
            raise ProductPromotionError("market_timing_product_persistence_not_yet_available")
        selected = next(
            item for item in cohort if item.experiment_run_id == request.source_experiment_run_id
        )
        context = result.context
        lane = _resolve_production_lane(
            activation_channel=context.activation_channel,
            market_keys=context.market_keys,
            instrument_families=context.instrument_families,
        )
        methods = rotation.methods if rotation is not None else current_research_method_registry()
        environment = methods.market_environment(context.market_execution_environment_key)
        if environment.benchmark_subject_security_key is None:
            raise ProductPromotionError("product_promotion_benchmark_identity_is_absent")
        benchmark_revision_id = context.binding(
            environment.benchmark_dataset_role
        ).dataset_revision_id
        selection = ProductAssetSelectionIdentity(
            mode=context.asset_selection_mode,
            security_sids=(
                context.available_security_sids if context.asset_selection_mode == "subset" else ()
            ),
        )

        signal_bindings = _selected_signal_bindings(
            result.signals.manifest_path,
            materialization_id=result.signals.materialization_id,
            dataset_id=result.signals.dataset_id,
            ordered_signal_definition_ids=(
                selected.strategy.source_model_request.ordered_signal_definition_ids
            ),
        )
        factor_definition_ids = {
            str(item["source_factor_definition_id"]) for item in signal_bindings
        }
        if rotation is not None and rotation.timing_factor_id is not None:
            factor_definition_ids.add(rotation.timing_factor_id)
        defense_key = selected.strategy.request.defense_variant_key
        if defense_key != "none":
            factor_definition_ids.add(
                current_research_method_registry().defense_source_factor_definition_id(defense_key)
            )
        model = _selected_model(result.models, selected.strategy.request.model_member_id)
        resolved_configuration = _resolved_configuration(
            result=result,
            selected=selected,
            signal_bindings=signal_bindings,
            model=model,
            production_lane=lane,
            selection=selection,
            benchmark_revision_id=benchmark_revision_id,
        )
        if rotation is not None:
            resolved_configuration.update(rotation.document)
            resolved_configuration["schema"] = "migratory_bird.product_resolved_configuration.v0.25"
        metrics_document, evaluation_windows = _evaluation_documents(cohort)
        lineage_document, warning_codes = self._lineage_and_warnings(
            result=result,
            cohort=cohort,
            model=model,
            signal_bindings=signal_bindings,
        )
        paths = _validated_paths(cohort)
        coverage_start = cast(date, paths[_COST_PROFILES[0]]["session_date"].iloc[0])
        coverage_end = cast(date, paths[_COST_PROFILES[0]]["session_date"].iloc[-1])
        promoted_at = datetime.now(UTC)
        semantic_partitions = tuple(
            ProductResearchEvidencePartition(
                cost_profile_key=cast(
                    Literal[
                        "standard_10bps_per_side",
                        "stress_20bps_per_side",
                    ],
                    cost,
                ),
                object_uri=f"pending/{cost}.parquet",
                payload_hash="0" * 64,
                row_count=len(paths[cost]),
                coverage_start=coverage_start,
                coverage_end=coverage_end,
            )
            for cost in _COST_PROFILES
        )
        evidence = ProductResearchEvidence(
            source_experiment_identity=(
                f"experiment-task:{snapshot.task_id}:cohort:{_cohort_target_fingerprint(selected)}"
            ),
            source_plan_fingerprint=result.plan_fingerprint,
            decision_schedule_key=selected.strategy.schedule.schedule_key,
            market_execution_environment_key=context.market_execution_environment_key,
            benchmark_policy_key=environment.benchmark_policy_key,
            benchmark_subject_security_key=environment.benchmark_subject_security_key,
            benchmark_dataset_revision_id=benchmark_revision_id,
            coverage_start=coverage_start,
            coverage_end=coverage_end,
            manifest_uri="pending/manifest.json",
            manifest_hash="0" * 64,
            resolved_configuration=resolved_configuration,
            metrics_document=metrics_document,
            evaluation_windows=evaluation_windows,
            lineage_document=lineage_document,
            warning_codes=warning_codes,
            partitions=semantic_partitions,
            promoted_at=promoted_at,
        )
        version = ProductVersionIdentity(
            stable_product_key=request.definition.product_key,
            contract_release_sha256=context.contract_release_sha256,
            product_research_evidence_fingerprint=evidence.evidence_fingerprint,
            research_asset_pool_revision_id=context.asset_pool_revision_id,
            factor_definition_ids=tuple(sorted(factor_definition_ids)),
            signal_transformation_fingerprints=tuple(
                sorted(str(item["transformation_fingerprint"]) for item in signal_bindings)
            ),
            model_family_and_preset_keys=(
                "model/"
                f"{model.request.family_key}/"
                f"{model.request.training_preset_key or 'deterministic'}",
            ),
            strategy_and_defense_preset_keys=tuple(
                sorted(
                    {
                        "strategy/"
                        f"{selected.strategy.request.variant_key}/"
                        f"{selected.strategy.request.preset_key}",
                        *({f"defense/{defense_key}"} if defense_key != "none" else set()),
                        *(
                            {f"timing/{selected.timing.method.method_key}"}
                            if selected.timing is not None
                            else set()
                        ),
                    }
                )
            ),
            decision_schedule_key=selected.strategy.schedule.schedule_key,
            backtest_policy_key=environment.backtest_policy_key,
            market_execution_environment_key=context.market_execution_environment_key,
            benchmark_policy_key=environment.benchmark_policy_key,
            research_asset_selection_identity=selection,
            production_activation_channel=lane.activation_channel,
            production_asset_selection_identity=selection,
            resolved_configuration=resolved_configuration,
        )
        prepared = _PreparedPromotion(
            evidence=evidence,
            version=version,
            product_definition_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:product-definition:{request.definition.product_key}",
            ),
            product_version_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:product-version:{version.semantic_fingerprint}",
            ),
            product_research_evidence_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:product-evidence:{version.semantic_fingerprint}",
            ),
        )
        prepared = self._materialize_evidence(prepared, paths)
        return self._persist(prepared, request.definition)

    def _lineage_and_warnings(
        self,
        *,
        result: ExperimentPipelineResult,
        cohort: tuple[ExperimentCellResult, ...],
        model: ModelRuntimeResult,
        signal_bindings: tuple[dict[str, object], ...],
    ) -> tuple[dict[str, object], tuple[str, ...]]:
        context = result.context
        with self._engine.connect() as connection:
            quality = _research_quality_document(
                connection,
                quality_gate_id=context.quality_gate_id,
                dataset_revision_ids={
                    *(item.dataset_revision_id for item in context.dataset_bindings),
                    *result.factors.dataset_revision_ids,
                    *(
                        uuid.UUID(item.timing.stream.binding.factor_series_revision_id)
                        for item in cohort
                        if item.timing is not None
                    ),
                },
            )
        lineage = _jsonable(
            {
                "run_context": context.identity_document(),
                "factor_materialization": {
                    "materialization_id": result.factors.materialization_id,
                    "factor_registry_fingerprint": result.factors.factor_registry_fingerprint,
                    "dataset_revision_ids": result.factors.dataset_revision_ids,
                },
                "signal_materialization": {
                    "materialization_id": result.signals.materialization_id,
                    "dataset_id": result.signals.dataset_id,
                    "selected_bindings": signal_bindings,
                },
                "model": {
                    "score_dataset_id": model.score_dataset_id,
                    "score_fingerprint": model.score_fingerprint,
                    "training_context_id": model.training_context.training_context_id,
                    "training_context_fingerprint": (
                        model.training_context.training_context_fingerprint
                    ),
                },
                "branches": [
                    {
                        "experiment_run_id": item.experiment_run_id,
                        "cost_profile_key": item.backtest.request.cost_profile_key,
                        "backtest_result_id": item.backtest.result_id,
                        "backtest_result_fingerprint": item.backtest.result_fingerprint,
                        "evaluation_id": item.evaluation.evaluation_id,
                        "evaluation_fingerprint": item.evaluation.evaluation_fingerprint,
                    }
                    for item in cohort
                ],
                "research_quality": quality,
            }
        )
        warnings = _source_warning_codes(lineage)
        warnings.update(_recognized_warnings(lineage))
        for item in cohort:
            if item.evaluation.quality_status != "passed":
                warnings.add(str(item.evaluation.quality_status))
        gate = quality.get("quality_gate")
        if isinstance(gate, Mapping):
            disclosure = gate.get("disclosure_document")
            if any(
                value == "evidence_backed_reconstruction"
                for value in _values_for_key(disclosure, "historical_membership")
            ) or any(value is False for value in _values_for_key(disclosure, "provider_pit_claim")):
                warnings.add("historical_membership_retrospective")
        return cast(dict[str, object], lineage), tuple(sorted(warnings))

    def _materialize_evidence(
        self,
        prepared: _PreparedPromotion,
        paths: Mapping[str, pd.DataFrame],
        *,
        attachments: Mapping[str, bytes] | None = None,
    ) -> _PreparedPromotion:
        fingerprint = prepared.version.semantic_fingerprint
        relative_root = Path(prepared.version.stable_product_key) / fingerprint
        target = (self._product_root / relative_root).resolve()
        if not target.is_relative_to(self._product_root):
            raise ProductPromotionError("product_promotion_object_path_escapes_root")
        if target.exists():
            evidence = _load_existing_evidence(
                self._product_root,
                target,
                prepared=prepared,
            )
            return _PreparedPromotion(
                evidence=evidence,
                version=prepared.version,
                product_definition_id=prepared.product_definition_id,
                product_version_id=prepared.product_version_id,
                product_research_evidence_id=prepared.product_research_evidence_id,
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{fingerprint}.", dir=target.parent))
        try:
            expected_attachments = prepared.evidence.resolved_configuration.get(
                "complete_evidence_files", {}
            )
            if not isinstance(expected_attachments, dict):
                raise ProductPromotionError("product_evidence_attachment_manifest_invalid")
            for name, payload in (attachments or {}).items():
                if Path(name).name != name or name in {
                    "manifest.json",
                    *[f"{c}.parquet" for c in _COST_PROFILES],
                }:
                    raise ProductPromotionError("product_evidence_attachment_name_invalid")
                if (
                    not isinstance(expected_attachments, dict)
                    or expected_attachments.get(name) != hashlib.sha256(payload).hexdigest()
                ):
                    raise ProductPromotionError("product_evidence_attachment_hash_mismatch")
                (temporary / name).write_bytes(payload)
            if set(attachments or {}) != set(expected_attachments):
                raise ProductPromotionError("product_evidence_attachment_missing")
            partitions: list[ProductResearchEvidencePartition] = []
            for cost in _COST_PROFILES:
                filename = f"{cost}.parquet"
                output = temporary / filename
                frame = paths[cost].copy()
                frame.insert(0, "cost_profile_key", cost)
                frame.insert(0, "product_version_id", str(prepared.product_version_id))
                frame.insert(
                    0,
                    "product_research_evidence_id",
                    str(prepared.product_research_evidence_id),
                )
                frame.to_parquet(output, index=False, compression="zstd")
                partitions.append(
                    ProductResearchEvidencePartition(
                        cost_profile_key=cast(
                            Literal[
                                "standard_10bps_per_side",
                                "stress_20bps_per_side",
                            ],
                            cost,
                        ),
                        object_uri=(relative_root / filename).as_posix(),
                        payload_hash=_file_sha256(output),
                        row_count=len(frame),
                        coverage_start=prepared.evidence.coverage_start,
                        coverage_end=prepared.evidence.coverage_end,
                    )
                )
            manifest_uri = (relative_root / "manifest.json").as_posix()
            manifest_document = {
                "schema": "migratory_bird.product_research_evidence.v0.24",
                "product_definition_id": str(prepared.product_definition_id),
                "product_version_id": str(prepared.product_version_id),
                "product_research_evidence_id": str(prepared.product_research_evidence_id),
                "product_version_fingerprint": fingerprint,
                "evidence_fingerprint": prepared.evidence.evidence_fingerprint,
                "promoted_at": prepared.evidence.promoted_at.isoformat(),
                "source_experiment_identity": (prepared.evidence.source_experiment_identity),
                "source_plan_fingerprint": prepared.evidence.source_plan_fingerprint,
                "decision_schedule_key": prepared.evidence.decision_schedule_key,
                "market_execution_environment_key": (
                    prepared.evidence.market_execution_environment_key
                ),
                "benchmark_policy_key": prepared.evidence.benchmark_policy_key,
                "benchmark_subject_security_key": (
                    prepared.evidence.benchmark_subject_security_key
                ),
                "benchmark_dataset_revision_id": str(
                    prepared.evidence.benchmark_dataset_revision_id
                ),
                "coverage_start": prepared.evidence.coverage_start.isoformat(),
                "coverage_end": prepared.evidence.coverage_end.isoformat(),
                "partitions": [item.model_dump(mode="json") for item in partitions],
                "resolved_configuration": prepared.evidence.resolved_configuration,
                "metrics_document": prepared.evidence.metrics_document,
                "evaluation_windows": prepared.evidence.evaluation_windows,
                "lineage_document": prepared.evidence.lineage_document,
                "warning_codes": list(prepared.evidence.warning_codes),
            }
            manifest_path = temporary / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    manifest_document,
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n",
                encoding="utf-8",
            )
            final_evidence = prepared.evidence.model_copy(
                update={
                    "manifest_uri": manifest_uri,
                    "manifest_hash": _file_sha256(manifest_path),
                    "partitions": tuple(partitions),
                }
            )
            if final_evidence.evidence_fingerprint != prepared.evidence.evidence_fingerprint:
                raise ProductPromotionError("product_promotion_storage_changed_semantic_identity")
            if target.exists():
                shutil.rmtree(temporary)
                final_evidence = _load_existing_evidence(
                    self._product_root,
                    target,
                    prepared=prepared,
                )
            else:
                os.replace(temporary, target)
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise
        return _PreparedPromotion(
            evidence=final_evidence,
            version=prepared.version,
            product_definition_id=prepared.product_definition_id,
            product_version_id=prepared.product_version_id,
            product_research_evidence_id=prepared.product_research_evidence_id,
        )

    def _persist(
        self,
        prepared: _PreparedPromotion,
        definition: ProductDefinitionSeed,
    ) -> ProductPromotionResult:
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            connection.execute(
                postgresql_insert(_DEFINITION)
                .values(
                    product_definition_id=prepared.product_definition_id,
                    product_key=definition.product_key,
                    display_name=definition.display_name,
                    description=definition.description,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=[_DEFINITION.c.product_key])
            )
            definition_row = (
                connection.execute(
                    select(_DEFINITION)
                    .where(_DEFINITION.c.product_key == definition.product_key)
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            if definition_row["product_definition_id"] != prepared.product_definition_id:
                raise ProductPromotionError("product_promotion_definition_identity_conflict")
            if (
                definition_row["display_name"] != definition.display_name
                or definition_row["description"] != definition.description
            ):
                raise ProductPromotionError("product_promotion_definition_display_metadata_differs")
            existing = (
                connection.execute(
                    select(_VERSION).where(
                        _VERSION.c.semantic_fingerprint == prepared.version.semantic_fingerprint
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                _verify_persisted_evidence(
                    connection,
                    prepared,
                    cast(Mapping[str, object], existing),
                )
                self._persist_rotation(connection, prepared, reused=True)
                return _promotion_result(prepared, int(existing["version_number"]), True)

            version_number = (
                int(
                    connection.scalar(
                        select(func.coalesce(func.max(_VERSION.c.version_number), 0)).where(
                            _VERSION.c.product_definition_id == prepared.product_definition_id
                        )
                    )
                    or 0
                )
                + 1
            )
            version_document = prepared.version.model_dump(mode="json")
            connection.execute(
                insert(_VERSION).values(
                    product_version_id=prepared.product_version_id,
                    product_definition_id=prepared.product_definition_id,
                    version_number=version_number,
                    **{
                        key: value
                        for key, value in version_document.items()
                        if key != "resolved_configuration"
                    },
                    resolved_configuration=prepared.version.resolved_configuration,
                    semantic_fingerprint=prepared.version.semantic_fingerprint,
                )
            )
            if (
                self._engine.url.database == "style_rotation_v030_candidate"
                and "research_framework_selection" in prepared.version.resolved_configuration
            ):
                from style_rotation.data.investment_scope import ProductInvestmentScopes

                ProductInvestmentScopes(self._engine).adopt_legacy(
                    prepared.product_version_id, connection=connection
                )
            from style_rotation.config.current_release import current_release_manifest

            if (
                current_release_manifest().system_version == "0.30.0"
                and "framework_selection" in prepared.version.resolved_configuration
            ):
                from style_rotation.product.execution_binding import publish_execution_binding

                publish_execution_binding(
                    self._engine,
                    prepared.product_version_id,
                    prepared.version.resolved_configuration,
                    current_release_manifest().contract_release.manifest_sha256,
                    connection=connection,
                )
            evidence_document = prepared.evidence.model_dump(mode="json")
            partitions = evidence_document.pop("partitions")
            connection.execute(
                insert(_EVIDENCE).values(
                    product_research_evidence_id=(prepared.product_research_evidence_id),
                    product_version_id=prepared.product_version_id,
                    row_count=prepared.evidence.row_count,
                    evidence_fingerprint=prepared.evidence.evidence_fingerprint,
                    **evidence_document,
                )
            )
            connection.execute(
                insert(_PARTITION),
                [
                    {
                        "product_research_evidence_id": (prepared.product_research_evidence_id),
                        **item,
                    }
                    for item in cast(list[dict[str, object]], partitions)
                ],
            )
            self._persist_rotation(connection, prepared)
        return _promotion_result(prepared, version_number, False)

    @staticmethod
    def _persist_rotation(
        connection: Connection, prepared: _PreparedPromotion, *, reused: bool = False
    ) -> None:
        if "rotation_promotion" in prepared.version.resolved_configuration:
            from style_rotation.product.rotation_promotion import persist_rotation_configuration

            persist_rotation_configuration(
                connection, prepared.product_version_id, prepared.version, require_existing=reused
            )


def _resolve_cohort(
    cells: tuple[ExperimentCellResult, ...],
    selected_run_id: uuid.UUID,
) -> tuple[ExperimentCellResult, ...]:
    selected = next(
        (item for item in cells if item.experiment_run_id == selected_run_id),
        None,
    )
    if selected is None:
        raise ProductPromotionError("product_promotion_source_branch_not_found")
    cohort = tuple(
        item
        for item in cells
        if _cohort_target_fingerprint(item) == _cohort_target_fingerprint(selected)
    )
    costs = tuple(sorted(item.backtest.request.cost_profile_key for item in cohort))
    if costs != _COST_PROFILES:
        raise ProductPromotionError("product_promotion_requires_exact_cost_cohort")
    if any(
        item.strategy.schedule.schedule_key != selected.strategy.schedule.schedule_key
        or _strategy_semantic_key(item) != _strategy_semantic_key(selected)
        or item.strategy.source_model_request != selected.strategy.source_model_request
        for item in cohort
    ):
        raise ProductPromotionError("product_promotion_cost_cohort_identity_differs")
    return tuple(sorted(cohort, key=lambda item: item.backtest.request.cost_profile_key))


def _cohort_target_fingerprint(item: ExperimentCellResult) -> str:
    """Costs pair on the executed target, including the exact timing input and floor."""
    if item.timing is not None:
        return item.timing.fingerprint
    return item.strategy.target_fingerprint


def _strategy_semantic_key(item: ExperimentCellResult) -> tuple[object, ...]:
    request = item.strategy.request
    return (
        request.strategy_member_id,
        request.model_member_id,
        request.variant_key,
        request.preset_key,
        request.research_mode,
        request.defense_variant_key,
    )


def _resolve_production_lane(
    *,
    activation_channel: str,
    market_keys: tuple[str, ...],
    instrument_families: tuple[str, ...],
) -> ProductionLaneDefinition:
    if len(market_keys) != 1 or len(instrument_families) != 1:
        raise ProductPromotionError("product_promotion_requires_one_market_asset_lane")
    matches = tuple(
        item
        for item in PRODUCTION_LANES.values()
        if item.research_source_channel == activation_channel
        and item.market_key == market_keys[0]
        and item.instrument_family == instrument_families[0]
    )
    if len(matches) != 1:
        raise ProductPromotionError("product_promotion_production_lane_is_not_unique")
    return matches[0]


def _selected_signal_bindings(
    manifest_path: Path,
    *,
    materialization_id: str,
    dataset_id: uuid.UUID,
    ordered_signal_definition_ids: tuple[str, ...],
) -> tuple[dict[str, object], ...]:
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProductPromotionError("product_promotion_signal_manifest_is_unreadable") from error
    if document.get("materialization_id") != materialization_id or document.get(
        "dataset_id"
    ) != str(dataset_id):
        raise ProductPromotionError("product_promotion_signal_manifest_identity_differs")
    bindings = document.get("signal_bindings")
    if not isinstance(bindings, list):
        raise ProductPromotionError("product_promotion_signal_bindings_are_absent")
    by_id = {
        str(item.get("signal_definition_id")): item for item in bindings if isinstance(item, dict)
    }
    try:
        selected = tuple(dict(by_id[key]) for key in ordered_signal_definition_ids)
    except KeyError as error:
        raise ProductPromotionError("product_promotion_model_signal_binding_is_absent") from error
    for item in selected:
        fingerprint = item.get("transformation_fingerprint")
        factor_id = item.get("source_factor_definition_id")
        if (
            not isinstance(fingerprint, str)
            or len(fingerprint) != 64
            or not isinstance(factor_id, str)
            or not factor_id
        ):
            raise ProductPromotionError("product_promotion_signal_binding_is_invalid")
    return selected


def _selected_model(
    models: tuple[ModelRuntimeResult, ...],
    model_member_id: str,
) -> ModelRuntimeResult:
    matches = tuple(item for item in models if item.request.model_member_id == model_member_id)
    if len(matches) != 1:
        raise ProductPromotionError("product_promotion_source_model_is_not_unique")
    return matches[0]


def _validated_paths(
    cohort: tuple[ExperimentCellResult, ...],
) -> dict[str, pd.DataFrame]:
    paths: dict[str, pd.DataFrame] = {}
    for item in cohort:
        cost = item.backtest.request.cost_profile_key
        source = item.backtest.daily_path
        missing = set(_PATH_COLUMNS).difference(source.columns)
        if missing:
            raise ProductPromotionError("product_promotion_daily_path_is_incomplete")
        frame = source.loc[:, _PATH_COLUMNS].copy()
        frame["session_date"] = pd.to_datetime(frame["session_date"]).dt.date
        if frame.empty or not frame["session_date"].is_monotonic_increasing:
            raise ProductPromotionError("product_promotion_daily_path_grid_is_invalid")
        if frame["session_date"].duplicated().any():
            raise ProductPromotionError("product_promotion_daily_path_grid_is_invalid")
        numeric = frame.loc[:, _PATH_COLUMNS[1:]].apply(pd.to_numeric, errors="coerce")
        if not np.isfinite(numeric.to_numpy(dtype=float)).all():
            raise ProductPromotionError("product_promotion_daily_path_contains_nonfinite_value")
        if (numeric[["gross_nav", "net_nav", "benchmark_nav"]] <= 0).any().any():
            raise ProductPromotionError("product_promotion_daily_path_contains_invalid_nav")
        frame.loc[:, _PATH_COLUMNS[1:]] = numeric
        paths[cost] = frame
    standard, stress = (paths[key] for key in _COST_PROFILES)
    if not standard["session_date"].equals(stress["session_date"]):
        raise ProductPromotionError("product_promotion_cost_profile_grids_differ")
    for column in ("gross_nav", "benchmark_nav"):
        if not np.allclose(
            standard[column].to_numpy(dtype=float),
            stress[column].to_numpy(dtype=float),
            rtol=0.0,
            atol=1e-12,
        ):
            raise ProductPromotionError("product_promotion_cost_neutral_paths_differ")
    return paths


def _resolved_configuration(
    *,
    result: ExperimentPipelineResult,
    selected: ExperimentCellResult,
    signal_bindings: tuple[dict[str, object], ...],
    model: ModelRuntimeResult,
    production_lane: ProductionLaneDefinition,
    selection: ProductAssetSelectionIdentity,
    benchmark_revision_id: uuid.UUID,
) -> dict[str, object]:
    context = result.context
    return cast(
        dict[str, object],
        _jsonable(
            {
                "schema": "migratory_bird.product_resolved_configuration.v0.24",
                "contract_release_sha256": (context.contract_release_sha256),
                "source_plan_fingerprint": result.plan_fingerprint,
                "run_context_id": context.run_context_id,
                "research_activation_channel": context.activation_channel,
                "research_asset_pool_revision_id": context.asset_pool_revision_id,
                "research_asset_selection": selection.model_dump(mode="json"),
                "dataset_bindings": [item.identity_document() for item in context.dataset_bindings],
                "factor_definition_ids": result.factors.definition_ids,
                "factor_dataset_revision_ids": result.factors.dataset_revision_ids,
                "selected_signal_bindings": signal_bindings,
                "model_request": model.request,
                "strategy_request": selected.strategy.request,
                "schedule": {
                    "schedule_id": selected.strategy.schedule.schedule_id,
                    "schedule_fingerprint": selected.strategy.schedule.schedule_fingerprint,
                    "schedule_key": selected.strategy.schedule.schedule_key,
                },
                "market_execution_environment_key": (context.market_execution_environment_key),
                "benchmark_dataset_revision_id": benchmark_revision_id,
                "window": context.window.identity_document(),
                "production_binding": {
                    "usage_profile": "production_current",
                    "lane": production_lane.lane,
                    "activation_channel": production_lane.activation_channel,
                    "asset_selection": selection.model_dump(mode="json"),
                },
            }
        ),
    )


def _evaluation_documents(
    cohort: tuple[ExperimentCellResult, ...],
) -> tuple[dict[str, object], dict[str, object]]:
    metrics: dict[str, object] = {}
    windows: dict[str, object] = {}
    for item in cohort:
        cost = item.backtest.request.cost_profile_key
        metrics[cost] = {
            "evaluation_id": str(item.evaluation.evaluation_id),
            "evaluation_fingerprint": item.evaluation.evaluation_fingerprint,
            "quality_status": item.evaluation.quality_status,
            "rows": _frame_records(item.evaluation.metrics),
        }
        windows[cost] = _frame_records(item.evaluation.windows)
    return metrics, windows


def _research_quality_document(
    connection: Connection,
    *,
    quality_gate_id: uuid.UUID,
    dataset_revision_ids: set[uuid.UUID],
) -> dict[str, object]:
    gate = (
        connection.execute(
            select(_QUALITY_GATE).where(_QUALITY_GATE.c.quality_gate_id == quality_gate_id)
        )
        .mappings()
        .one_or_none()
    )
    if gate is None:
        raise ProductPromotionError("product_promotion_quality_gate_is_absent")
    pending = set(dataset_revision_ids)
    all_revisions: set[uuid.UUID] = set()
    inputs: list[Mapping[str, object]] = []
    qualified_ids: set[uuid.UUID] = set()
    source_ids: set[uuid.UUID] = set()
    while pending:
        batch = pending - all_revisions
        if not batch:
            break
        all_revisions.update(batch)
        rows = (
            connection.execute(
                select(_DATASET_INPUT).where(_DATASET_INPUT.c.dataset_revision_id.in_(batch))
            )
            .mappings()
            .all()
        )
        inputs.extend(cast(Iterable[Mapping[str, object]], rows))
        for row in rows:
            kind = row["input_kind"]
            input_id = cast(uuid.UUID, row["input_id"])
            if kind == "dataset_revision" and input_id not in all_revisions:
                pending.add(input_id)
            elif kind == "qualified_import_snapshot":
                qualified_ids.add(input_id)
            elif kind == "source_snapshot":
                source_ids.add(input_id)
    revisions = (
        connection.execute(
            select(_DATASET_REVISION).where(
                _DATASET_REVISION.c.dataset_revision_id.in_(all_revisions)
            )
        )
        .mappings()
        .all()
    )
    assessments = (
        connection.execute(
            select(_DATASET_QUALITY).where(
                _DATASET_QUALITY.c.dataset_revision_id.in_(all_revisions)
            )
        )
        .mappings()
        .all()
    )
    qualified = (
        connection.execute(
            select(_QUALIFIED_IMPORT).where(
                _QUALIFIED_IMPORT.c.import_snapshot_id.in_(qualified_ids)
            )
        )
        .mappings()
        .all()
        if qualified_ids
        else []
    )
    sources = (
        connection.execute(
            select(_SOURCE_SNAPSHOT).where(_SOURCE_SNAPSHOT.c.snapshot_id.in_(source_ids))
        )
        .mappings()
        .all()
        if source_ids
        else []
    )
    return cast(
        dict[str, object],
        _jsonable(
            {
                "quality_gate": dict(gate),
                "dataset_revisions": [dict(item) for item in revisions],
                "dataset_quality_assessments": [dict(item) for item in assessments],
                "dataset_revision_inputs": [dict(item) for item in inputs],
                "qualified_import_snapshots": [dict(item) for item in qualified],
                "source_snapshots": [dict(item) for item in sources],
            }
        ),
    )


def _load_existing_evidence(
    root: Path,
    target: Path,
    *,
    prepared: _PreparedPromotion,
) -> ProductResearchEvidence:
    manifest_path = target / "manifest.json"
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProductPromotionError("product_promotion_existing_evidence_is_invalid") from error
    expected = {
        "product_definition_id": str(prepared.product_definition_id),
        "product_version_id": str(prepared.product_version_id),
        "product_research_evidence_id": str(prepared.product_research_evidence_id),
        "product_version_fingerprint": prepared.version.semantic_fingerprint,
        "evidence_fingerprint": prepared.evidence.evidence_fingerprint,
        "source_experiment_identity": prepared.evidence.source_experiment_identity,
        "source_plan_fingerprint": prepared.evidence.source_plan_fingerprint,
        "decision_schedule_key": prepared.evidence.decision_schedule_key,
        "market_execution_environment_key": (prepared.evidence.market_execution_environment_key),
        "benchmark_policy_key": prepared.evidence.benchmark_policy_key,
        "benchmark_subject_security_key": (prepared.evidence.benchmark_subject_security_key),
        "benchmark_dataset_revision_id": str(prepared.evidence.benchmark_dataset_revision_id),
        "coverage_start": prepared.evidence.coverage_start.isoformat(),
        "coverage_end": prepared.evidence.coverage_end.isoformat(),
        "resolved_configuration": prepared.evidence.resolved_configuration,
        "metrics_document": prepared.evidence.metrics_document,
        "evaluation_windows": prepared.evidence.evaluation_windows,
        "lineage_document": prepared.evidence.lineage_document,
        "warning_codes": list(prepared.evidence.warning_codes),
    }
    if any(document.get(key) != value for key, value in expected.items()):
        raise ProductPromotionError("product_promotion_existing_evidence_identity_differs")
    raw_partitions = document.get("partitions")
    if not isinstance(raw_partitions, list):
        raise ProductPromotionError("product_promotion_existing_evidence_is_invalid")
    partitions = tuple(
        ProductResearchEvidencePartition.model_validate(item) for item in raw_partitions
    )
    for item in partitions:
        path = (root / item.object_uri).resolve()
        if not path.is_relative_to(root) or _file_sha256(path) != item.payload_hash:
            raise ProductPromotionError("product_promotion_existing_payload_failed_verification")
    attachment_hashes = prepared.evidence.resolved_configuration.get("complete_evidence_files", {})
    if not isinstance(attachment_hashes, dict):
        raise ProductPromotionError("product_evidence_attachment_manifest_invalid")
    for name, expected_hash in attachment_hashes.items():
        attachment = (target / name).resolve()
        if attachment.parent != target.resolve() or _file_sha256(attachment) != expected_hash:
            raise ProductPromotionError("product_evidence_attachment_failed_verification")
    promoted_at = datetime.fromisoformat(str(document["promoted_at"]))
    evidence = prepared.evidence.model_copy(
        update={
            "manifest_uri": manifest_path.relative_to(root).as_posix(),
            "manifest_hash": _file_sha256(manifest_path),
            "partitions": partitions,
            "promoted_at": promoted_at,
        }
    )
    if evidence.evidence_fingerprint != prepared.evidence.evidence_fingerprint:
        raise ProductPromotionError("product_promotion_existing_evidence_semantics_differ")
    return evidence


def _verify_persisted_evidence(
    connection: Connection,
    prepared: _PreparedPromotion,
    version_row: Mapping[str, object],
) -> None:
    if (
        version_row["product_definition_id"] != prepared.product_definition_id
        or version_row["product_version_id"] != prepared.product_version_id
        or version_row["resolved_configuration"] != prepared.version.resolved_configuration
    ):
        raise ProductPromotionError("product_promotion_existing_version_identity_differs")
    evidence = (
        connection.execute(
            select(_EVIDENCE).where(_EVIDENCE.c.product_version_id == prepared.product_version_id)
        )
        .mappings()
        .one_or_none()
    )
    partitions = (
        connection.execute(
            select(_PARTITION).where(
                _PARTITION.c.product_research_evidence_id == prepared.product_research_evidence_id
            )
        )
        .mappings()
        .all()
    )
    if (
        evidence is None
        or evidence["resolved_configuration"] != prepared.evidence.resolved_configuration
        or evidence["product_research_evidence_id"] != prepared.product_research_evidence_id
        or evidence["evidence_fingerprint"] != prepared.evidence.evidence_fingerprint
        or evidence["manifest_uri"] != prepared.evidence.manifest_uri
        or evidence["manifest_hash"] != prepared.evidence.manifest_hash
        or int(cast(int, evidence["row_count"])) != prepared.evidence.row_count
        or len(partitions) != 2
    ):
        raise ProductPromotionError("product_promotion_existing_database_evidence_differs")
    expected_partitions = {
        item.cost_profile_key: item.model_dump(mode="json") for item in prepared.evidence.partitions
    }
    observed_partitions = {
        str(item["cost_profile_key"]): {
            "cost_profile_key": item["cost_profile_key"],
            "object_uri": item["object_uri"],
            "payload_hash": item["payload_hash"],
            "row_count": item["row_count"],
            "coverage_start": item["coverage_start"].isoformat(),
            "coverage_end": item["coverage_end"].isoformat(),
        }
        for item in partitions
    }
    if observed_partitions != expected_partitions:
        raise ProductPromotionError("product_promotion_existing_database_evidence_differs")


def _promotion_result(
    prepared: _PreparedPromotion,
    version_number: int,
    reused: bool,
) -> ProductPromotionResult:
    return ProductPromotionResult(
        product_definition_id=prepared.product_definition_id,
        product_version_id=prepared.product_version_id,
        product_research_evidence_id=prepared.product_research_evidence_id,
        product_key=prepared.version.stable_product_key,
        version_number=version_number,
        product_version_fingerprint=prepared.version.semantic_fingerprint,
        evidence_fingerprint=prepared.evidence.evidence_fingerprint,
        warning_codes=prepared.evidence.warning_codes,
        reused=reused,
    )


def _frame_records(frame: pd.DataFrame) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], _jsonable(frame.to_dict(orient="records")))


def _jsonable(value: object) -> object:
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date, uuid.UUID, Path)):
        return value.isoformat() if isinstance(value, (datetime, date)) else str(value)
    if isinstance(value, np.generic):
        return _jsonable(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _recognized_warnings(value: object) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for item in value.values():
            found.update(_recognized_warnings(item))
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        for item in value:
            found.update(_recognized_warnings(item))
    elif isinstance(value, str) and value in _RECONSTRUCTION_WARNINGS:
        found.add(value)
    return found


def _source_warning_codes(value: object) -> set[str]:
    found: set[str] = set()
    if isinstance(value, Mapping):
        for key in ("warning_codes", "reason_codes", "known_limitations"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                found.add(candidate)
            elif isinstance(candidate, Iterable) and not isinstance(
                candidate, (str, bytes, Mapping)
            ):
                found.update(item for item in candidate if isinstance(item, str) and item)
        if value.get("severity") == "warning":
            reason_code = value.get("reason_code")
            if isinstance(reason_code, str) and reason_code:
                found.add(reason_code)
        for item in value.values():
            found.update(_source_warning_codes(item))
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        for item in value:
            found.update(_source_warning_codes(item))
    return found


def _values_for_key(value: object, key: str) -> list[object]:
    found: list[object] = []
    if isinstance(value, Mapping):
        for candidate, item in value.items():
            if candidate == key:
                found.append(item)
            found.extend(_values_for_key(item, key))
    elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        for item in value:
            found.extend(_values_for_key(item, key))
    return found


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as error:
        raise ProductPromotionError("product_promotion_evidence_object_is_unreadable") from error
    return digest.hexdigest()


__all__ = [
    "ProductPromotionBoundary",
    "ProductPromotionError",
    "ProductPromotionRequest",
    "ProductPromotionResult",
    "ProductPromotionService",
]
