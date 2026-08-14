from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService
from style_rotation.v022.aggregation_work_runtime import AggregationWorkExecutor
from style_rotation.v022.dag import GraphDagService
from style_rotation.v022.payload_runtime import LocalPayloadObjectStore
from style_rotation.v022.product_monitoring import OOSMonitoringService
from style_rotation.v022.product_runtime import ProductDecisionService, RuntimeArtifactSet
from style_rotation.v022.representative_pipeline_runtime import (
    materialize_representative_processing,
)
from style_rotation.v022.suite_runtime_commands import (
    SuiteRuntimeCommandService,
    SuiteRuntimeSubmitCommand,
)
from style_rotation.v022.suite_runtime_worker import MODEL_MIGRATION_REGISTRY
from style_rotation.v022.suite_typed_work_runtime import (
    RepresentativePortfolioMarketInputLoader,
    TypedSuiteWorkExecutor,
)

_RUNTIME_VERSION = "v022-product-decision-runtime-1"


@dataclass(frozen=True, slots=True)
class ProductDecisionWorkerOutcome:
    status: Literal["idle", "completed", "missing", "failed"]
    product_enrollment_id: uuid.UUID | None = None
    decision_session_id: uuid.UUID | None = None
    product_decision_id: uuid.UUID | None = None
    research_suite_id: uuid.UUID | None = None
    graph_run_id: uuid.UUID | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _DueDecision:
    product_enrollment_id: uuid.UUID
    execution_version_id: uuid.UUID
    monitoring_policy_version_id: uuid.UUID
    configuration_snapshot_id: uuid.UUID
    compiled_research_graph_id: uuid.UUID
    decision_session_id: uuid.UUID
    session_date: date
    decision_cutoff_at: datetime


@dataclass(frozen=True, slots=True)
class _RuntimeOutputs:
    artifacts: RuntimeArtifactSet
    target_document: dict[str, Any]


class ProductDecisionWorker:
    """Execute one due v0.22 Product session from its frozen Execution Version."""

    def __init__(
        self,
        engine: Engine,
        *,
        payload_directory: str | Path,
        worker_key: str,
    ) -> None:
        if not worker_key.strip():
            raise ValueError("v0.22 Product Decision worker key is required")
        self._engine = engine
        self._worker_key = worker_key
        object_root = Path(payload_directory).resolve()
        object_store = LocalPayloadObjectStore(object_root)
        self._dag = GraphDagService(engine)
        self._aggregation = AggregationWorkExecutor(
            engine,
            object_store=object_store,
            object_root=object_root,
            model_registry_path=MODEL_MIGRATION_REGISTRY,
        )
        self._typed = TypedSuiteWorkExecutor(
            engine,
            object_store=object_store,
            object_root=object_root,
            portfolio_input_loader=RepresentativePortfolioMarketInputLoader(engine),
        )
        self._decisions = ProductDecisionService(engine)
        self._monitoring = OOSMonitoringService(engine)

        def materialize_sources(
            compiled_research_graph_id: uuid.UUID,
            requested_range: dict[str, object],
            executor_version: str,
            environment_fingerprint: str,
            requested_by: str,
        ) -> None:
            materialize_representative_processing(
                engine,
                object_store=object_store,
                compiled_research_graph_id=compiled_research_graph_id,
                requested_start=date.fromisoformat(cast(str, requested_range["start"])),
                requested_end=date.fromisoformat(cast(str, requested_range["end"])),
                requested_by=requested_by,
                executor_version=executor_version,
                environment_fingerprint=environment_fingerprint,
            )

        self._commands = SuiteRuntimeCommandService(
            engine, materialize_sources=materialize_sources
        )

    def run_once(
        self, *, observed_at: datetime | None = None
    ) -> ProductDecisionWorkerOutcome:
        known_at = observed_at or datetime.now(UTC)
        if known_at.tzinfo is None:
            raise ValueError("Product Decision worker observed_at must be timezone-aware")
        with self._engine.connect() as connection:
            due = _next_due_decision(connection, known_at)
        if due is None:
            return ProductDecisionWorkerOutcome("idle")
        requested_range = self._requested_range(due)
        if requested_range is None:
            publication = self._decisions.publish(
                product_enrollment_id=due.product_enrollment_id,
                decision_session_id=due.decision_session_id,
                evidence_class="prospective_oos",
                decision_status="missing",
                decision_document={
                    "decision_session": due.session_date.isoformat(),
                    "decision_cutoff_at": due.decision_cutoff_at.isoformat(),
                },
                quality_document={"state": "missing", "input_frozen": False},
                reason_codes=("input_data_unavailable_at_cutoff",),
            )
            self._publish_monitoring(due, signal_coverage="0")
            return ProductDecisionWorkerOutcome(
                "missing",
                due.product_enrollment_id,
                due.decision_session_id,
                publication.product_decision_id,
                reason="input_data_unavailable_at_cutoff",
            )
        actor_key = f"v022-product:{due.product_enrollment_id}"
        submission_key = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.22:product-session:{due.product_enrollment_id}:"
            f"{due.decision_session_id}",
        )
        environment = sha256_hexdigest(
            {"contract_version": "v0.22.0", "runtime": _RUNTIME_VERSION}
        )
        try:
            submission = self._commands.submit_command(
                SuiteRuntimeSubmitCommand(
                    compiled_research_graph_id=due.compiled_research_graph_id,
                    submission_key=submission_key,
                    requested_by=actor_key,
                    requested_range=requested_range,
                    executor_version=_RUNTIME_VERSION,
                    environment_fingerprint=environment,
                )
            )
            self._drain(submission.graph_run_id)
            outputs = self._runtime_outputs(submission.graph_run_id, due)
            decision_document = _decision_document(due, outputs.target_document)
            if decision_document is None:
                publication = self._decisions.publish(
                    product_enrollment_id=due.product_enrollment_id,
                    decision_session_id=due.decision_session_id,
                    evidence_class="prospective_oos",
                    decision_status="missing",
                    decision_document={
                        "decision_session": due.session_date.isoformat(),
                        "decision_cutoff_at": due.decision_cutoff_at.isoformat(),
                    },
                    quality_document={"state": "missing", "input_frozen": True},
                    reason_codes=("scheduled_session_has_no_strategy_target",),
                )
                self._publish_monitoring(due, signal_coverage="0")
                return ProductDecisionWorkerOutcome(
                    "missing",
                    due.product_enrollment_id,
                    due.decision_session_id,
                    publication.product_decision_id,
                    submission.research_suite_id,
                    submission.graph_run_id,
                    "scheduled_session_has_no_strategy_target",
                )
            publication = self._decisions.publish(
                product_enrollment_id=due.product_enrollment_id,
                decision_session_id=due.decision_session_id,
                evidence_class="prospective_oos",
                decision_status="completed",
                decision_document=decision_document,
                quality_document={
                    "state": "accepted",
                    "input_frozen": True,
                    "price_basis": "back_adjusted",
                    "market_price_mapping_required": True,
                    "warning_codes": [
                        "back_adjusted_research_requires_market_price_mapping"
                    ],
                },
                runtime_artifacts=outputs.artifacts,
            )
            self._publish_monitoring(due, signal_coverage="1")
            return ProductDecisionWorkerOutcome(
                "completed",
                due.product_enrollment_id,
                due.decision_session_id,
                publication.product_decision_id,
                submission.research_suite_id,
                submission.graph_run_id,
            )
        except Exception as error:
            return ProductDecisionWorkerOutcome(
                "failed",
                due.product_enrollment_id,
                due.decision_session_id,
                reason=f"{type(error).__name__}: {error}",
            )

    def _publish_monitoring(
        self, due: _DueDecision, *, signal_coverage: str
    ) -> None:
        engine = ArtifactService(self._engine).publish(
            artifact_type="v022_monitoring_engine_version",
            artifact_key="v022_product_oos_monitoring_v1",
            version_number=1,
            semantic_payload={
                "contract_version": "v0.22.0",
                "engine_key": "product_oos_monitoring",
                "version_number": 1,
                "metric": "signal_coverage",
            },
            content_payload={
                "contract_version": "v0.22.0",
                "engine_key": "product_oos_monitoring",
                "version_number": 1,
                "metric": "signal_coverage",
            },
            reason="publish deterministic v0.22 Product monitoring engine",
        )
        self._monitoring.publish(
            product_enrollment_id=due.product_enrollment_id,
            monitoring_policy_version_id=due.monitoring_policy_version_id,
            monitoring_engine_artifact_id=engine.artifact_id,
            as_of_decision_session_id=due.decision_session_id,
            known_at=due.decision_cutoff_at,
            metrics_document={"signal_coverage": signal_coverage},
        )

    def _requested_range(self, due: _DueDecision) -> dict[str, object] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT max(input.coverage_start) AS coverage_start,
                           min(input.coverage_end) AS coverage_end,
                           bool_or(session.session_date=:session) AS session_exists
                      FROM experiment.v022_configuration_execution_context_binding binding
                      JOIN workspace.v022_compiled_execution_data_input input
                        ON input.compiled_execution_data_context_id=
                           binding.compiled_execution_data_context_id
                      LEFT JOIN catalog.calendar_session session
                        ON session.calendar_version_id=input.calendar_version_id
                       AND session.session_date=:session
                     WHERE binding.configuration_snapshot_id=:configuration
                    """
                ),
                {
                    "configuration": due.configuration_snapshot_id,
                    "session": due.session_date,
                },
            ).mappings().one()
        if (
            row["coverage_start"] is None
            or row["coverage_end"] is None
            or row["coverage_end"] < due.session_date
            or row["coverage_start"] > due.session_date
            or row["session_exists"] is not True
        ):
            return None
        return {
            "start": row["coverage_start"].isoformat(),
            "end": due.session_date.isoformat(),
        }

    def _drain(self, graph_run_id: uuid.UUID) -> None:
        while True:
            claim = self._dag.claim(graph_run_id, worker_key=self._worker_key)
            if claim is None:
                with self._engine.connect() as connection:
                    status = connection.scalar(
                        text(
                            "SELECT status FROM workspace.v022_graph_run "
                            "WHERE graph_run_id=:run"
                        ),
                        {"run": graph_run_id},
                    )
                if status != "completed":
                    raise RuntimeError(
                        f"Product Decision Graph Run stopped before completion: {status}"
                    )
                return
            try:
                if claim.work_kind == "aggregation":
                    self._aggregation.execute(
                        graph_run_id=graph_run_id,
                        claim=claim,
                        worker_key=self._worker_key,
                    )
                elif claim.work_kind in {
                    "strategy_target",
                    "defense_decision",
                    "sleeve_merge",
                    "portfolio_cell",
                }:
                    self._typed.execute_claim(
                        graph_run_id=graph_run_id,
                        claim=claim,
                        worker_key=self._worker_key,
                    )
                else:
                    raise RuntimeError(
                        f"Unexpected Product Decision Work kind: {claim.work_kind}"
                    )
            except Exception:
                self._dag.finish(
                    claim,
                    worker_key=self._worker_key,
                    status="failed",
                    details={"reason": "product_decision_runtime_failed"},
                )
                raise

    def _runtime_outputs(
        self, graph_run_id: uuid.UUID, due: _DueDecision
    ) -> _RuntimeOutputs:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT raw_manifest.artifact_id AS input_manifest_artifact_id,
                           aggregation.artifact_id AS aggregation_run_artifact_id,
                           strategy_path.artifact_id AS strategy_target_artifact_id,
                           defense_path.artifact_id AS defense_decision_artifact_id,
                           merge_path.artifact_id AS merged_target_artifact_id,
                           merge_path.target_document
                      FROM experiment.v022_suite_runtime_plan plan
                      JOIN strategy.v022_strategy_target_work_spec strategy_spec
                        ON strategy_spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                       AND strategy_spec.configuration_snapshot_id=:configuration
                      JOIN strategy.v022_strategy_target_path strategy_path
                        ON strategy_path.graph_work_item_id=strategy_spec.graph_work_item_id
                      JOIN strategy.v022_sleeve_merge_work_spec merge_spec
                        ON merge_spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                       AND merge_spec.configuration_snapshot_id=:configuration
                      JOIN strategy.v022_merged_portfolio_target_path merge_path
                        ON merge_path.graph_work_item_id=merge_spec.graph_work_item_id
                      LEFT JOIN defense.v022_defense_decision_work_spec defense_spec
                        ON defense_spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                       AND defense_spec.configuration_snapshot_id=:configuration
                      LEFT JOIN defense.v022_defense_decision_path defense_path
                        ON defense_path.graph_work_item_id=defense_spec.graph_work_item_id
                      JOIN aggregation.graph_run_aggregation_binding aggregation_binding
                        ON aggregation_binding.graph_run_id=plan.graph_run_id
                       AND aggregation_binding.graph_work_item_id=
                           strategy_spec.source_aggregation_work_item_id
                      JOIN aggregation.aggregation_run aggregation
                        ON aggregation.aggregation_run_id=
                           aggregation_binding.aggregation_run_id
                      JOIN experiment.v022_configuration_execution_context_binding context_binding
                        ON context_binding.configuration_snapshot_id=:configuration
                      JOIN workspace.v022_compiled_execution_data_input input
                        ON input.compiled_execution_data_context_id=
                           context_binding.compiled_execution_data_context_id
                       AND input.input_key='canonical_market_bars'
                      JOIN data.v022_execution_context_payload_binding raw_binding
                        ON raw_binding.compiled_execution_data_context_id=
                           input.compiled_execution_data_context_id
                       AND raw_binding.dataset_publication_id=input.dataset_publication_id
                      JOIN processing.feature_version feature_version
                        ON feature_version.feature_version_id=raw_binding.feature_version_id
                      JOIN processing.feature_variant feature_variant
                        ON feature_variant.feature_variant_id=
                           feature_version.feature_variant_id
                       AND feature_variant.variant_key='adjusted_close'
                      JOIN data.payload_manifest raw_manifest
                        ON raw_manifest.payload_manifest_id=raw_binding.payload_manifest_id
                     WHERE plan.graph_run_id=:run
                    """
                ),
                {
                    "run": graph_run_id,
                    "configuration": due.configuration_snapshot_id,
                },
            ).mappings().one()
        return _RuntimeOutputs(
            RuntimeArtifactSet(
                input_manifest_artifact_id=row["input_manifest_artifact_id"],
                aggregation_run_artifact_id=row["aggregation_run_artifact_id"],
                strategy_target_artifact_id=row["strategy_target_artifact_id"],
                defense_decision_artifact_id=row["defense_decision_artifact_id"],
                merged_target_artifact_id=row["merged_target_artifact_id"],
            ),
            cast(dict[str, Any], row["target_document"]),
        )


def _next_due_decision(
    connection: Connection, observed_at: datetime
) -> _DueDecision | None:
    row = connection.execute(
        text(
            """
            SELECT enrollment.product_enrollment_id,enrollment.execution_version_id,
                   enrollment.monitoring_policy_version_id,
                   execution.configuration_snapshot_id,
                   configuration.compiled_research_graph_id,
                   session.decision_session_id,session.session_date,
                   session.decision_cutoff_at
              FROM product.v022_product_enrollment enrollment
              JOIN lineage.artifact enrollment_artifact
                ON enrollment_artifact.artifact_id=enrollment.artifact_id
               AND enrollment_artifact.status='published'
              JOIN product.v022_execution_version execution
                ON execution.execution_version_id=enrollment.execution_version_id
              JOIN experiment.v022_research_configuration_snapshot configuration
                ON configuration.configuration_snapshot_id=
                   execution.configuration_snapshot_id
              JOIN product.v022_decision_schedule_session session
                ON session.decision_schedule_version_id=
                   enrollment.decision_schedule_version_id
              JOIN product.v022_decision_schedule_session first_session
                ON first_session.decision_session_id=
                   enrollment.first_eligible_decision_session_id
              LEFT JOIN LATERAL (
                SELECT event.to_lifecycle
                  FROM product.v022_enrollment_lifecycle_event event
                 WHERE event.product_enrollment_id=enrollment.product_enrollment_id
                   AND event.effective_at<=:observed_at
                 ORDER BY event.effective_at DESC,event.sequence_number DESC
                 LIMIT 1
              ) lifecycle ON true
             WHERE session.ordinal>=first_session.ordinal
               AND session.decision_cutoff_at<=:observed_at
               AND coalesce(lifecycle.to_lifecycle,'active')='active'
               AND NOT EXISTS (
                 SELECT 1 FROM product.v022_product_decision decision
                  WHERE decision.execution_version_id=enrollment.execution_version_id
                    AND decision.decision_session_id=session.decision_session_id
               )
             ORDER BY session.decision_cutoff_at,enrollment.product_enrollment_id
             LIMIT 1
            """
        ),
        {"observed_at": observed_at},
    ).mappings().one_or_none()
    if row is None:
        return None
    return _DueDecision(
        row["product_enrollment_id"],
        row["execution_version_id"],
        row["monitoring_policy_version_id"],
        row["configuration_snapshot_id"],
        row["compiled_research_graph_id"],
        row["decision_session_id"],
        row["session_date"],
        row["decision_cutoff_at"],
    )


def _decision_document(
    due: _DueDecision, target_document: dict[str, Any]
) -> dict[str, Any] | None:
    decision_key = due.session_date.isoformat()
    identities = [
        item
        for item in cast(list[dict[str, Any]], target_document["decision_identity"])
        if item["decision_date"] == decision_key
    ]
    if len(identities) != 1:
        return None
    targets = [
        item
        for item in cast(
            list[dict[str, Any]], target_document["ordered_net_asset_targets"]
        )
        if item["decision_date"] == decision_key
    ]
    reserves = [
        item
        for item in cast(list[dict[str, Any]], target_document["reserve_target"])
        if item["decision_date"] == decision_key
    ]
    if not targets or len(reserves) != 1:
        return None
    return {
        "decision_session": decision_key,
        "decision_cutoff_at": due.decision_cutoff_at.isoformat(),
        "target_identity": identities[0],
        "ordered_net_asset_targets": targets,
        "reserve_target": reserves[0],
        "execution_timing": "next_scheduled_open",
        "market_price_basis": "raw_open_at_execution",
        "research_signal_price_basis": "back_adjusted",
    }
