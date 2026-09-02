from __future__ import annotations

import json
import traceback
import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, cast

from sqlalchemy import Engine, bindparam, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.forward_return_calculator import ForwardReturnCalculationError
from style_rotation.experiment.diagnostics.jobs import ProcessingDiagnosticJobService
from style_rotation.experiment.result_interval_publication import (
    ResultIntervalDiagnosticPublicationService,
)
from style_rotation.factor.graph_materialization import (
    materialize_graph_factor_selection,
)
from style_rotation.runtime.aggregation_work_runtime import AggregationWorkExecutor
from style_rotation.runtime.dag import GraphDagService
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.ranking_cohort import RankingCohortService
from style_rotation.runtime.representative_pipeline_runtime import (
    materialize_representative_processing,
    publish_frozen_market_raw_payloads,
)
from style_rotation.runtime.runtime_contract import (
    V022RuntimeContractError,
    V022RuntimeDataError,
)
from style_rotation.runtime.runtime_telemetry import (
    LocalRuntimeTelemetry,
    PeriodicLeaseHeartbeat,
    RuntimeTelemetryIdentity,
    process_rss_bytes,
)
from style_rotation.runtime.suite_element_diagnostics import SuiteElementDiagnosticService
from style_rotation.runtime.suite_result_evidence import SuiteResultEvidenceService
from style_rotation.runtime.suite_runtime_commands import (
    SUITE_RUNTIME_EXECUTOR_VERSION,
    SuiteMaterializationPins,
    SuiteRuntimeCommandService,
)
from style_rotation.runtime.suite_runtime_planner import (
    PROCESSING_RUNTIME_EXECUTOR_VERSION,
    RUNTIME_CATALOG_VERSION,
    processing_runtime_environment_fingerprint,
)
from style_rotation.runtime.suite_typed_work_runtime import (
    RepresentativePortfolioMarketInputLoader,
    TypedSuiteWorkExecutor,
)
from style_rotation.runtime.trainable_aggregation_work_runtime import (
    TrainableAggregationWorkExecutor,
)

MODEL_MIGRATION_REGISTRY = (
    Path(__file__).resolve().parents[3] / "v0.22" / "m5" / "model-migration-registry.v0.22.0.json"
)


@dataclass(frozen=True, slots=True)
class SuiteRuntimeWorkerOutcome:
    status: Literal["idle", "processed", "completed", "failed"]
    research_suite_id: uuid.UUID | None = None
    graph_run_id: uuid.UUID | None = None
    graph_work_item_id: uuid.UUID | None = None


class SuiteRuntimeWorker:
    """Materialize, plan, and execute one recoverable v0.22 Suite work item."""

    def __init__(
        self,
        engine: Engine,
        *,
        payload_directory: str | Path,
        worker_key: str,
    ) -> None:
        if not worker_key.strip():
            raise ValueError("v0.22 Suite worker key is required")
        self._engine = engine
        self._worker_key = worker_key
        object_root = Path(payload_directory).resolve()
        object_store = LocalPayloadObjectStore(object_root)

        def processing_environment_fingerprint() -> str:
            return processing_runtime_environment_fingerprint(object_root)

        self._dag = GraphDagService(engine)
        self._telemetry = LocalRuntimeTelemetry()
        self._aggregation = AggregationWorkExecutor(
            engine,
            object_store=object_store,
            object_root=object_root,
            model_registry_path=MODEL_MIGRATION_REGISTRY,
        )
        self._trainable_aggregation = TrainableAggregationWorkExecutor(
            engine,
            object_store=object_store,
            object_root=object_root,
        )
        self._typed = TypedSuiteWorkExecutor(
            engine,
            object_store=object_store,
            object_root=object_root,
            portfolio_input_loader=RepresentativePortfolioMarketInputLoader(engine),
        )
        self._evidence = SuiteResultEvidenceService(engine)
        self._interval_diagnostics = ResultIntervalDiagnosticPublicationService(engine)
        self._ranking = RankingCohortService(engine)
        self._element_diagnostics = SuiteElementDiagnosticService(engine, object_root=object_root)
        self._processing_diagnostics = ProcessingDiagnosticJobService(engine)

        def materialize_sources(
            compiled_research_graph_id: uuid.UUID,
            requested_range: dict[str, object],
            _executor_version: str,
            _environment_fingerprint: str,
            requested_by: str,
            evaluation_cohort_version_id: uuid.UUID | None,
        ) -> SuiteMaterializationPins | None:
            with self._telemetry.span(
                RuntimeTelemetryIdentity(
                    worker_key=self._worker_key,
                    stage="processing_materialization",
                ),
                details={
                    "compiled_research_graph_id": compiled_research_graph_id,
                    "requested_start": requested_range["start"],
                    "requested_end": requested_range["end"],
                },
            ) as span:
                v023_materialized = materialize_graph_factor_selection(
                    engine,
                    cache_root=(object_root / "artifacts" / "v023_factor_materialization"),
                    compiled_research_graph_id=compiled_research_graph_id,
                    evaluation_start=date.fromisoformat(cast(str, requested_range["start"])),
                    evaluation_end=date.fromisoformat(cast(str, requested_range["end"])),
                    evaluation_cohort_version_id=evaluation_cohort_version_id,
                )
                v023_aggregation_v2_routed = (
                    v023_materialized is not None
                    and _graph_uses_v023_aggregation_v2(engine, compiled_research_graph_id)
                )
                legacy_materialized = None
                v023_raw_payloads = None
                # Every native v0.23 Graph ultimately executes a Portfolio
                # Cell, which requires the same frozen back-adjusted market
                # proof even when its Aggregation is deterministic rather than
                # supervised Aggregation v2.
                if v023_materialized is not None:
                    v023_raw_payloads = publish_frozen_market_raw_payloads(
                        engine,
                        object_store=object_store,
                        compiled_execution_data_context_id=(
                            _compiled_execution_context_id(engine, compiled_research_graph_id)
                        ),
                        requested_start=date.fromisoformat(cast(str, requested_range["start"])),
                        requested_end=date.fromisoformat(cast(str, requested_range["end"])),
                    )
                if v023_materialized is None or (
                    v023_materialized.signal_result is None and not v023_aggregation_v2_routed
                ):
                    legacy_materialized = materialize_representative_processing(
                        engine,
                        object_store=object_store,
                        compiled_research_graph_id=compiled_research_graph_id,
                        requested_start=date.fromisoformat(cast(str, requested_range["start"])),
                        requested_end=date.fromisoformat(cast(str, requested_range["end"])),
                        requested_by=requested_by,
                        executor_version=PROCESSING_RUNTIME_EXECUTOR_VERSION,
                        environment_fingerprint=processing_environment_fingerprint(),
                    )
                manifests = (
                    tuple(
                        item.payload_manifest_id
                        for item in legacy_materialized.raw_payloads.outputs
                    )
                    + tuple(
                        item.payload_manifest_id
                        for item in legacy_materialized.stage3_outputs.values()
                    )
                    if legacy_materialized is not None
                    else tuple(item.payload_manifest_id for item in v023_raw_payloads.outputs)
                    if v023_raw_payloads is not None
                    else ()
                )
                span.record(
                    v023_selection_fingerprint=(
                        v023_materialized.selection_fingerprint
                        if v023_materialized is not None
                        else None
                    ),
                    v023_factor_cache_reused=(
                        v023_materialized.asset_result.reused
                        if v023_materialized is not None
                        else None
                    ),
                    v023_factor_definition_count=(
                        v023_materialized.asset_result.definition_count
                        if v023_materialized is not None
                        else 0
                    ),
                    v023_signal_cache_reused=(
                        v023_materialized.signal_result.reused
                        if v023_materialized is not None
                        and v023_materialized.signal_result is not None
                        else None
                    ),
                    v023_aggregation_v2_routed=v023_aggregation_v2_routed,
                    v023_signal_count=(
                        v023_materialized.signal_result.signal_count
                        if v023_materialized is not None
                        and v023_materialized.signal_result is not None
                        else 0
                    ),
                    raw_output_count=(
                        len(legacy_materialized.raw_payloads.outputs)
                        if legacy_materialized is not None
                        else 0
                    ),
                    stage3_output_count=(
                        len(legacy_materialized.stage3_outputs)
                        if legacy_materialized is not None
                        else 0
                    ),
                    cache_hit_count=(
                        sum(
                            item.reused_publication
                            for item in legacy_materialized.raw_payloads.outputs
                        )
                        + sum(
                            item.reused_publication
                            for item in legacy_materialized.stage3_outputs.values()
                        )
                        if legacy_materialized is not None
                        else 0
                    ),
                    **_payload_manifest_metrics(engine, manifests),
                )
                if v023_materialized is None:
                    return None
                if v023_materialized.factor_binding_id is None:
                    raise ValueError("v023_factor_materialization_binding_missing")
                return SuiteMaterializationPins(
                    compiled_research_graph_id=compiled_research_graph_id,
                    requested_start=date.fromisoformat(cast(str, requested_range["start"])),
                    evaluation_end=date.fromisoformat(cast(str, requested_range["end"])),
                    factor_binding_id=v023_materialized.factor_binding_id,
                    factor_artifact_id=v023_materialized.asset_artifact_id,
                    factor_cache_key=v023_materialized.asset_result.cache_key,
                    signal_binding_id=v023_materialized.signal_binding_id,
                    signal_artifact_id=v023_materialized.signal_artifact_id,
                    signal_cache_key=(
                        v023_materialized.signal_result.cache_key
                        if v023_materialized.signal_result is not None
                        else None
                    ),
                    context_source_fingerprint=(v023_materialized.context_source_fingerprint),
                )

        self._commands = SuiteRuntimeCommandService(
            engine,
            materialize_sources=materialize_sources,
            source_environment_fingerprint=processing_environment_fingerprint,
        )

    def run_once(
        self, *, research_suite_ids: tuple[uuid.UUID, ...] | None = None
    ) -> SuiteRuntimeWorkerOutcome:
        with self._engine.connect() as lock_connection:
            suite_id = _lock_next_suite(lock_connection, research_suite_ids)
            if suite_id is None:
                return SuiteRuntimeWorkerOutcome("idle")
            try:
                run_id = _latest_active_run(lock_connection, suite_id)
                if run_id is None:
                    for obsolete_run_id in _obsolete_active_runs(lock_connection, suite_id):
                        self._dag.cancel_run(obsolete_run_id)
                    try:
                        run_id = self._commands.process_suite(suite_id).graph_run_id
                    except Exception as error:
                        _record_suite_planning_failure(
                            self._engine,
                            research_suite_id=suite_id,
                            worker_key=self._worker_key,
                            error=error,
                        )
                        _cancel_failed_batch_siblings(
                            self._engine,
                            dag=self._dag,
                            failed_suite_id=suite_id,
                        )
                        return SuiteRuntimeWorkerOutcome("failed", suite_id)
                claim = self._dag.claim(run_id, worker_key=self._worker_key)
                if claim is None:
                    status = _run_status(lock_connection, run_id)
                    if status == "completed":
                        self._finalize_completed_suite(suite_id)
                    return SuiteRuntimeWorkerOutcome(
                        "completed" if status == "completed" else "processed",
                        suite_id,
                        run_id,
                    )
                try:
                    with self._telemetry.span(
                        RuntimeTelemetryIdentity(
                            worker_key=self._worker_key,
                            stage=claim.work_kind,
                            research_suite_id=suite_id,
                            graph_run_id=run_id,
                            graph_work_item_id=claim.graph_work_item_id,
                            work_kind=claim.work_kind,
                        )
                    ) as span:
                        with PeriodicLeaseHeartbeat(
                            lambda: self._dag.renew(
                                claim,
                                worker_key=self._worker_key,
                            )
                        ) as lease:
                            if claim.work_kind == "aggregation":
                                execution_mode = _aggregation_execution_mode(
                                    lock_connection,
                                    graph_run_id=run_id,
                                    graph_work_item_id=claim.graph_work_item_id,
                                )
                                executor = (
                                    self._trainable_aggregation
                                    if execution_mode == "supervised"
                                    else self._aggregation
                                )
                                aggregation_publication = executor.execute(
                                    graph_run_id=run_id,
                                    claim=claim,
                                    worker_key=self._worker_key,
                                )
                                publication_manifest_id = (
                                    aggregation_publication.payload_manifest_id
                                )
                                reused_publication = aggregation_publication.reused_publication
                                span.record(execution_mode=execution_mode)
                            elif claim.work_kind in {
                                "strategy_target",
                                "defense_decision",
                                "sleeve_merge",
                                "portfolio_cell",
                            }:
                                typed_publication = self._typed.execute_claim(
                                    graph_run_id=run_id,
                                    claim=claim,
                                    worker_key=self._worker_key,
                                )
                                publication_manifest_id = typed_publication.payload_manifest_id
                                reused_publication = typed_publication.reused_publication
                            else:
                                raise RuntimeError(
                                    f"Unexpected runnable v0.22 Work kind: {claim.work_kind}"
                                )
                        span.record(
                            reused_publication=reused_publication,
                            **_payload_manifest_metrics(
                                self._engine,
                                (publication_manifest_id,),
                            ),
                        )
                        if lease.error is not None and _work_item_status(
                            self._engine, claim.graph_work_item_id
                        ) not in {"completed", "reused"}:
                            raise RuntimeError("Graph Work lease heartbeat failed") from lease.error
                except Exception as error:
                    contract_details = (
                        error.details
                        if isinstance(error, V022RuntimeContractError | V022RuntimeDataError)
                        else {}
                    )
                    runtime_details = _runtime_failure_evidence(
                        self._engine,
                        error=error,
                        contract_details=contract_details,
                    )
                    self._dag.finish(
                        claim,
                        worker_key=self._worker_key,
                        status="failed",
                        details={
                            "error_type": type(error).__name__,
                            "message": str(error),
                            "details": runtime_details,
                        },
                    )
                    _cancel_failed_batch_siblings(
                        self._engine,
                        dag=self._dag,
                        failed_suite_id=suite_id,
                    )
                    return SuiteRuntimeWorkerOutcome(
                        "failed", suite_id, run_id, claim.graph_work_item_id
                    )
                status = _run_status(lock_connection, run_id)
                if status == "completed":
                    self._finalize_completed_suite(suite_id)
                return SuiteRuntimeWorkerOutcome(
                    "completed" if status == "completed" else "processed",
                    suite_id,
                    run_id,
                    claim.graph_work_item_id,
                )
            finally:
                if lock_connection.in_transaction():
                    lock_connection.rollback()
                lock_connection.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"),
                    {"key": f"v022-suite-runtime:{suite_id}"},
                )
                lock_connection.commit()

    def _finalize_completed_suite(self, suite_id: uuid.UUID) -> None:
        with self._telemetry.span(
            RuntimeTelemetryIdentity(
                worker_key=self._worker_key,
                stage="result_evidence",
                research_suite_id=suite_id,
            )
        ) as span:
            evidence = self._evidence.publish(suite_id)
            span.record(publication_count=len(evidence.publications))
        # Interval diagnostics are immutable derived evidence. A sidecar failure
        # cannot rewrite or invalidate the already accepted Result Evidence.
        with (
            suppress(Exception),
            self._telemetry.span(
                RuntimeTelemetryIdentity(
                    worker_key=self._worker_key,
                    stage="result_interval_diagnostics",
                    research_suite_id=suite_id,
                )
            ) as span,
        ):
            publications = tuple(
                self._interval_diagnostics.publish(item.result_evidence_snapshot_id)
                for item in evidence.publications
            )
            span.record(interval_diagnostic_count=len(publications))
        with self._telemetry.span(
            RuntimeTelemetryIdentity(
                worker_key=self._worker_key,
                stage="ranking_publication",
                research_suite_id=suite_id,
            )
        ) as span:
            finalization = self._ranking.finalize_for_suite(
                suite_id,
                finalized_by=self._worker_key,
            )
            span.record(
                ranking_publication_outcome=finalization.publication_outcome,
                ranking_eligible_member_count=finalization.eligible_member_count,
            )
        # Node diagnostics are a non-blocking sidecar.  Enqueue failures never
        # mutate an already accepted experiment Result.
        with (
            suppress(Exception),
            self._telemetry.span(
                RuntimeTelemetryIdentity(
                    worker_key=self._worker_key,
                    stage="processing_diagnostic_enqueue",
                    research_suite_id=suite_id,
                )
            ) as span,
        ):
            jobs = self._processing_diagnostics.enqueue_automatic_for_suite(suite_id)
            span.record(processing_diagnostic_job_count=len(jobs))
        # Legacy element diagnostics traverse Processing Node manifests. v0.23
        # Factor/Signal materializations have their own direct lineage and must not
        # be misclassified as a missing legacy element closure.
        if not _suite_uses_v023_materialization(self._engine, suite_id):
            # Element diagnostics are auxiliary research evidence. A provider gap
            # in their forward-return panel must not invalidate an accepted result.
            with (
                suppress(ForwardReturnCalculationError),
                self._telemetry.span(
                    RuntimeTelemetryIdentity(
                        worker_key=self._worker_key,
                        stage="element_diagnostics",
                        research_suite_id=suite_id,
                    )
                ),
            ):
                self._element_diagnostics.publish(suite_id)


def _record_suite_planning_failure(
    engine: Engine,
    *,
    research_suite_id: uuid.UUID,
    worker_key: str,
    error: Exception,
) -> uuid.UUID:
    stack = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    details = {
        "error_type": type(error).__name__,
        "message": str(error),
        "reason_code": getattr(error, "reason_code", None),
        "details": getattr(error, "details", {}),
        "stack": stack[-32000:],
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                "SELECT research_suite_id FROM experiment.v022_research_suite "
                "WHERE research_suite_id=:suite FOR UPDATE"
            ),
            {"suite": research_suite_id},
        ).one()
        attempt_ordinal = int(
            connection.scalar(
                text(
                    "SELECT COALESCE(MAX(attempt_ordinal),-1)+1 "
                    "FROM experiment.v023_suite_runtime_planning_failure "
                    "WHERE research_suite_id=:suite"
                ),
                {"suite": research_suite_id},
            )
        )
        fingerprint = sha256_hexdigest(
            {
                "research_suite_id": str(research_suite_id),
                "attempt_ordinal": attempt_ordinal,
                "worker_key": worker_key,
                "executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
                "failure": details,
            }
        )
        failure_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird:v0.23:suite-planning-failure:{fingerprint}"
        )
        connection.execute(
            text(
                """
                INSERT INTO experiment.v023_suite_runtime_planning_failure (
                  suite_runtime_planning_failure_id,research_suite_id,attempt_ordinal,
                  failure_fingerprint,worker_key,executor_version,failure_details
                ) VALUES (
                  :id,:suite,:ordinal,:fingerprint,:worker,:executor,CAST(:details AS jsonb)
                )
                """
            ),
            {
                "id": failure_id,
                "suite": research_suite_id,
                "ordinal": attempt_ordinal,
                "fingerprint": fingerprint,
                "worker": worker_key,
                "executor": SUITE_RUNTIME_EXECUTOR_VERSION,
                "details": json.dumps(details, sort_keys=True, default=str),
            },
        )
    return failure_id


def _runtime_failure_evidence(
    engine: Engine,
    *,
    error: Exception,
    contract_details: dict[str, object],
) -> dict[str, object]:
    """Capture bounded operational evidence without changing research identity."""

    stack = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    wait_snapshot: list[dict[str, object]] = []
    with suppress(Exception), engine.connect() as connection:
        wait_snapshot = [
            dict(row)
            for row in connection.execute(
                text(
                    """
                    SELECT pid,state,wait_event_type,wait_event,backend_type
                      FROM pg_stat_activity
                     WHERE datname=current_database()
                       AND pid<>pg_backend_pid()
                       AND state<>'idle'
                     ORDER BY pid
                     LIMIT 20
                    """
                )
            ).mappings()
        ]
    return {
        "contract_details": contract_details,
        "python_stack": stack[-32000:],
        "database_wait_snapshot": wait_snapshot,
        "last_successful_checkpoint": contract_details.get("last_successful_checkpoint"),
        "partition": contract_details.get("partition"),
        "fold": contract_details.get("fold"),
        "resource_snapshot": {"rss_bytes": process_rss_bytes()},
    }


def _payload_manifest_metrics(
    engine: Engine,
    payload_manifest_ids: tuple[uuid.UUID, ...],
) -> dict[str, object]:
    if not payload_manifest_ids:
        return {"output_rows": 0, "output_bytes": 0, "output_partitions": 0}
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    """
                SELECT coalesce(sum(row_or_item_count),0) AS output_rows,
                       coalesce(sum(byte_size),0) AS output_bytes,
                       coalesce(sum(partition_count),0) AS output_partitions
                  FROM data.payload_manifest
                WHERE payload_manifest_id IN :manifests
                """
                ).bindparams(bindparam("manifests", expanding=True)),
                {"manifests": payload_manifest_ids},
            )
            .mappings()
            .one()
        )
    return {
        "output_rows": int(row["output_rows"]),
        "output_bytes": int(row["output_bytes"]),
        "output_partitions": int(row["output_partitions"]),
    }


def _work_item_status(engine: Engine, graph_work_item_id: uuid.UUID) -> str | None:
    with engine.connect() as connection:
        return cast(
            str | None,
            connection.scalar(
                text(
                    "SELECT status FROM workspace.v022_graph_work_item "
                    "WHERE graph_work_item_id=:work"
                ),
                {"work": graph_work_item_id},
            ),
        )


def _aggregation_execution_mode(
    connection: Connection,
    *,
    graph_run_id: uuid.UUID,
    graph_work_item_id: uuid.UUID,
) -> Literal["deterministic", "supervised"]:
    mode = connection.scalar(
        text(
            """
            SELECT version.execution_mode
              FROM aggregation.graph_run_aggregation_binding binding
              JOIN aggregation.aggregation_run run
                ON run.aggregation_run_id=binding.aggregation_run_id
              JOIN aggregation.aggregation_version version
                ON version.aggregation_version_id=run.aggregation_version_id
             WHERE binding.graph_run_id=:run
               AND binding.graph_work_item_id=:work
            """
        ),
        {"run": graph_run_id, "work": graph_work_item_id},
    )
    if mode not in {"deterministic", "supervised"}:
        raise V022RuntimeContractError(
            "aggregation_execution_mode_missing",
            "Aggregation Work lacks one exact supported execution mode",
        )
    return cast(Literal["deterministic", "supervised"], mode)


def _lock_next_suite(
    connection: Connection,
    allowed_suite_ids: tuple[uuid.UUID, ...] | None = None,
) -> uuid.UUID | None:
    if allowed_suite_ids is not None and not allowed_suite_ids:
        return None
    allowed_clause = (
        " AND suite.research_suite_id IN :allowed_suite_ids"
        if allowed_suite_ids is not None
        else ""
    )
    candidates = connection.scalars(
        text(
            """
            SELECT suite.research_suite_id
              FROM experiment.v022_research_suite suite
              JOIN lineage.artifact artifact
                ON artifact.artifact_id=suite.artifact_id
               AND artifact.status='published'
              JOIN workspace.compiled_research_graph graph
                ON graph.compiled_research_graph_id=suite.compiled_research_graph_id
              JOIN workspace.v022_catalog_release catalog_release
                ON catalog_release.catalog_release_id=graph.catalog_release_id
              LEFT JOIN experiment.v022_research_suite_graph_run_binding binding
                ON binding.research_suite_id=suite.research_suite_id
              LEFT JOIN workspace.v022_graph_run run
                ON run.graph_run_id=binding.graph_run_id
             WHERE (binding.graph_run_id IS NOT NULL
                    OR catalog_release.version_number=:runtime_catalog_version)
               AND EXISTS (
                 SELECT 1
                   FROM experiment.v022_suite_launch_batch_child active_child
                   JOIN experiment.v022_suite_launch_batch_round active_batch
                     ON active_batch.suite_launch_batch_id=
                        active_child.suite_launch_batch_id
                   JOIN workspace.v022_research_round active_round
                     ON active_round.research_round_id=active_batch.research_round_id
                  WHERE active_child.research_suite_id=suite.research_suite_id
                     AND active_round.status='active'
               )
               AND NOT EXISTS (
                 SELECT 1
                   FROM experiment.v023_suite_runtime_planning_failure failure
                  WHERE failure.research_suite_id=suite.research_suite_id
                    AND NOT EXISTS (
                      SELECT 1
                        FROM experiment.v022_research_suite_graph_run_binding retry_binding
                        JOIN workspace.v022_graph_run retry_run
                          ON retry_run.graph_run_id=retry_binding.graph_run_id
                       WHERE retry_binding.research_suite_id=suite.research_suite_id
                         AND retry_run.created_at > failure.failed_at
                    )
               )
               AND NOT EXISTS (
                 SELECT 1
                   FROM experiment.v022_suite_launch_batch_child candidate_child
                   JOIN experiment.v022_suite_launch_batch_child sibling_child
                     ON sibling_child.suite_launch_batch_id=
                        candidate_child.suite_launch_batch_id
                    AND sibling_child.research_suite_id<>
                        candidate_child.research_suite_id
                   LEFT JOIN experiment.v023_suite_runtime_planning_failure
                             sibling_planning_failure
                     ON sibling_planning_failure.research_suite_id=
                        sibling_child.research_suite_id
                   LEFT JOIN experiment.v022_research_suite_graph_run_binding
                             sibling_binding
                     ON sibling_binding.research_suite_id=
                        sibling_child.research_suite_id
                   LEFT JOIN workspace.v022_graph_run sibling_run
                     ON sibling_run.graph_run_id=sibling_binding.graph_run_id
                  WHERE candidate_child.research_suite_id=suite.research_suite_id
                    AND (
                      sibling_planning_failure.research_suite_id IS NOT NULL
                      OR sibling_run.status='failed'
                    )
               )
            """
            + allowed_clause
            + """
               AND (binding.graph_run_id IS NULL
                OR run.status IN ('ready','running')
                OR run.status='completed' AND EXISTS (
                     SELECT 1
                       FROM experiment.v022_suite_runtime_plan plan
                       JOIN experiment.v022_portfolio_cell_work_spec spec
                         ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                       JOIN experiment.v022_portfolio_cell_runtime_result result
                         ON result.graph_work_item_id=spec.graph_work_item_id
                      WHERE plan.graph_run_id=run.graph_run_id
                        AND plan.executor_version=:runtime_executor_version
                        AND (NOT EXISTS (
                          SELECT 1
                            FROM experiment.v022_result_evidence_snapshot evidence
                           WHERE evidence.result_artifact_id=result.artifact_id
                        ) OR NOT EXISTS (
                          SELECT 1
                            FROM experiment.v023_suite_ranking_finalization finalization
                           WHERE finalization.research_suite_id=suite.research_suite_id
                        ) OR NOT EXISTS (
                          SELECT 1
                            FROM experiment.v022_result_evidence_snapshot evidence
                            JOIN experiment.v023_result_interval_diagnostic diagnostic
                              ON diagnostic.result_evidence_snapshot_id=
                                 evidence.result_evidence_snapshot_id
                           WHERE evidence.result_artifact_id=result.artifact_id
                        ) OR (
                          plan.v023_signal_materialization_artifact_id IS NULL
                          AND plan.v023_factor_materialization_artifact_id IS NULL
                          AND NOT EXISTS (
                            SELECT 1
                              FROM experiment.v022_result_element_diagnostic diagnostic
                             WHERE diagnostic.result_artifact_id=result.artifact_id
                          )
                        )
                   )
                ))
             ORDER BY suite.created_at,suite.research_suite_id
             LIMIT 32
            """
        ).bindparams(
            *(
                (bindparam("allowed_suite_ids", expanding=True),)
                if allowed_suite_ids is not None
                else ()
            )
        ),
        {
            "runtime_catalog_version": RUNTIME_CATALOG_VERSION,
            "runtime_executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
            **({"allowed_suite_ids": allowed_suite_ids} if allowed_suite_ids is not None else {}),
        },
    ).all()
    for suite_id in candidates:
        locked = connection.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"),
            {"key": f"v022-suite-runtime:{suite_id}"},
        )
        if locked is True:
            return cast(uuid.UUID, suite_id)
    return None


def _cancel_failed_batch_siblings(
    engine: Engine,
    *,
    dag: GraphDagService,
    failed_suite_id: uuid.UUID,
) -> tuple[uuid.UUID, ...]:
    """Release only live sibling Runs in the failed Suite's exact launch batch.

    ``GraphDagService.cancel_run`` preserves shared Work: it releases this Run's
    consumer bindings and requests Work cancellation only when no other live
    consumer remains.
    """

    with engine.connect() as connection:
        sibling_run_ids = tuple(
            cast(uuid.UUID, run_id)
            for run_id in connection.scalars(
                text(
                    """
                    SELECT DISTINCT ON (sibling.research_suite_id)
                           run.graph_run_id
                      FROM experiment.v022_suite_launch_batch_child failed
                      JOIN experiment.v022_suite_launch_batch_child sibling
                        ON sibling.suite_launch_batch_id=
                           failed.suite_launch_batch_id
                       AND sibling.research_suite_id<>failed.research_suite_id
                      JOIN experiment.v022_research_suite_graph_run_binding binding
                        ON binding.research_suite_id=sibling.research_suite_id
                      JOIN workspace.v022_graph_run run
                        ON run.graph_run_id=binding.graph_run_id
                     WHERE failed.research_suite_id=:failed_suite
                       AND run.status IN ('planning','ready','running')
                     ORDER BY sibling.research_suite_id,binding.binding_ordinal DESC
                    """
                ),
                {"failed_suite": failed_suite_id},
            )
        )
    for run_id in sibling_run_ids:
        dag.cancel_run(run_id)
    return sibling_run_ids


def _latest_active_run(connection: Connection, research_suite_id: uuid.UUID) -> uuid.UUID | None:
    return cast(
        uuid.UUID | None,
        connection.scalar(
            text(
                """
                SELECT run.graph_run_id
                  FROM experiment.v022_research_suite_graph_run_binding binding
                  JOIN workspace.v022_graph_run run
                    ON run.graph_run_id=binding.graph_run_id
                  JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=run.graph_run_id
                 WHERE binding.research_suite_id=:suite
                   AND plan.executor_version=:runtime_executor_version
                   AND (
                     run.status IN ('ready','running') OR
                     run.status='completed' AND EXISTS (
                       SELECT 1
                         FROM experiment.v022_portfolio_cell_work_spec spec
                         JOIN experiment.v022_portfolio_cell_runtime_result result
                           ON result.graph_work_item_id=spec.graph_work_item_id
                        WHERE spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                          AND (NOT EXISTS (
                            SELECT 1
                              FROM experiment.v022_result_evidence_snapshot evidence
                             WHERE evidence.result_artifact_id=result.artifact_id
                          ) OR NOT EXISTS (
                            SELECT 1
                              FROM experiment.v023_suite_ranking_finalization finalization
                             WHERE finalization.research_suite_id=:suite
                          ) OR NOT EXISTS (
                            SELECT 1
                              FROM experiment.v022_result_evidence_snapshot evidence
                              JOIN experiment.v023_result_interval_diagnostic diagnostic
                                ON diagnostic.result_evidence_snapshot_id=
                                   evidence.result_evidence_snapshot_id
                             WHERE evidence.result_artifact_id=result.artifact_id
                          ) OR (
                            plan.v023_signal_materialization_artifact_id IS NULL
                            AND plan.v023_factor_materialization_artifact_id IS NULL
                            AND NOT EXISTS (
                              SELECT 1
                                FROM experiment.v022_result_element_diagnostic diagnostic
                               WHERE diagnostic.result_artifact_id=result.artifact_id
                            )
                          )
                          )
                     )
                   )
                 ORDER BY run.created_at DESC LIMIT 1
                """
            ),
            {
                "suite": research_suite_id,
                "runtime_executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
            },
        ),
    )


def _graph_uses_v023_aggregation_v2(engine: Engine, compiled_research_graph_id: uuid.UUID) -> bool:
    with engine.connect() as connection:
        count = connection.scalar(
            text(
                "SELECT count(*) FROM workspace.v023_compiled_aggregation_v2_binding "
                "WHERE compiled_research_graph_id=:graph"
            ),
            {"graph": compiled_research_graph_id},
        )
    return bool(count)


def _compiled_execution_context_id(
    engine: Engine, compiled_research_graph_id: uuid.UUID
) -> uuid.UUID:
    with engine.connect() as connection:
        context_id = connection.scalar(
            text(
                "SELECT compiled_execution_data_context_id "
                "FROM workspace.v022_compiled_execution_data_context "
                "WHERE compiled_research_graph_id=:graph"
            ),
            {"graph": compiled_research_graph_id},
        )
    if not isinstance(context_id, uuid.UUID):
        raise V022RuntimeContractError(
            "v023_raw_payload_context_missing",
            "Aggregation v2 requires one exact compiled Execution Data Context",
        )
    return context_id


def _suite_uses_v023_materialization(engine: Engine, research_suite_id: uuid.UUID) -> bool:
    with engine.connect() as connection:
        count = connection.scalar(
            text(
                """
                SELECT count(*)
                  FROM experiment.v022_suite_runtime_plan plan
                 WHERE plan.research_suite_id=:suite
                   AND (plan.v023_signal_materialization_artifact_id IS NOT NULL
                        OR plan.v023_factor_materialization_artifact_id IS NOT NULL)
                """
            ),
            {"suite": research_suite_id},
        )
    return bool(count)


def _obsolete_active_runs(
    connection: Connection, research_suite_id: uuid.UUID
) -> tuple[uuid.UUID, ...]:
    """Return active Suite Runs whose runtime identity is no longer executable."""

    return tuple(
        cast(uuid.UUID, item)
        for item in connection.scalars(
            text(
                """
                SELECT run.graph_run_id
                  FROM experiment.v022_research_suite_graph_run_binding binding
                  JOIN workspace.v022_graph_run run
                    ON run.graph_run_id=binding.graph_run_id
                  JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=run.graph_run_id
                 WHERE binding.research_suite_id=:suite
                   AND run.status IN ('ready','running')
                   AND plan.executor_version<>:runtime_executor_version
                 ORDER BY binding.binding_ordinal
                """
            ),
            {
                "suite": research_suite_id,
                "runtime_executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
            },
        )
    )


def _run_status(connection: Connection, graph_run_id: uuid.UUID) -> str:
    status = connection.scalar(
        text("SELECT status FROM workspace.v022_graph_run WHERE graph_run_id=:run"),
        {"run": graph_run_id},
    )
    if not isinstance(status, str):
        raise RuntimeError(f"v0.22 Graph Run not found: {graph_run_id}")
    return status
