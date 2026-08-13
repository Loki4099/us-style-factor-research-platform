from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.v022.aggregation_work_runtime import AggregationWorkExecutor
from style_rotation.v022.dag import GraphDagService
from style_rotation.v022.payload_runtime import LocalPayloadObjectStore
from style_rotation.v022.representative_pipeline_runtime import (
    materialize_representative_processing,
)
from style_rotation.v022.suite_element_diagnostics import SuiteElementDiagnosticService
from style_rotation.v022.suite_result_evidence import SuiteResultEvidenceService
from style_rotation.v022.suite_runtime_commands import SuiteRuntimeCommandService
from style_rotation.v022.suite_typed_work_runtime import (
    RepresentativePortfolioMarketInputLoader,
    TypedSuiteWorkExecutor,
)

MODEL_MIGRATION_REGISTRY = (
    Path(__file__).resolve().parents[3]
    / "v0.22"
    / "m5"
    / "model-migration-registry.v0.22.0.json"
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
        self._evidence = SuiteResultEvidenceService(engine)
        self._element_diagnostics = SuiteElementDiagnosticService(
            engine, object_root=object_root
        )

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
                requested_start=date.fromisoformat(
                    cast(str, requested_range["start"])
                ),
                requested_end=date.fromisoformat(cast(str, requested_range["end"])),
                requested_by=requested_by,
                executor_version=executor_version,
                environment_fingerprint=environment_fingerprint,
            )

        self._commands = SuiteRuntimeCommandService(
            engine, materialize_sources=materialize_sources
        )

    def run_once(self) -> SuiteRuntimeWorkerOutcome:
        with self._engine.connect() as lock_connection:
            suite_id = _lock_next_suite(lock_connection)
            if suite_id is None:
                return SuiteRuntimeWorkerOutcome("idle")
            try:
                run_id = _latest_active_run(lock_connection, suite_id)
                if run_id is None:
                    run_id = self._commands.process_suite(suite_id).graph_run_id
                claim = self._dag.claim(run_id, worker_key=self._worker_key)
                if claim is None:
                    status = _run_status(lock_connection, run_id)
                    if status == "completed":
                        self._evidence.publish(suite_id)
                        self._element_diagnostics.publish(suite_id)
                    return SuiteRuntimeWorkerOutcome(
                        "completed" if status == "completed" else "processed",
                        suite_id,
                        run_id,
                    )
                try:
                    if claim.work_kind == "aggregation":
                        self._aggregation.execute(
                            graph_run_id=run_id,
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
                            graph_run_id=run_id,
                            claim=claim,
                            worker_key=self._worker_key,
                        )
                    else:
                        raise RuntimeError(
                            f"Unexpected runnable v0.22 Work kind: {claim.work_kind}"
                        )
                except Exception as error:
                    self._dag.finish(
                        claim,
                        worker_key=self._worker_key,
                        status="failed",
                        details={
                            "error_type": type(error).__name__,
                            "message": str(error),
                        },
                    )
                    return SuiteRuntimeWorkerOutcome(
                        "failed", suite_id, run_id, claim.graph_work_item_id
                    )
                status = _run_status(lock_connection, run_id)
                if status == "completed":
                    self._evidence.publish(suite_id)
                    self._element_diagnostics.publish(suite_id)
                return SuiteRuntimeWorkerOutcome(
                    "completed" if status == "completed" else "processed",
                    suite_id,
                    run_id,
                    claim.graph_work_item_id,
                )
            finally:
                lock_connection.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"),
                    {"key": f"v022-suite-runtime:{suite_id}"},
                )


def _lock_next_suite(connection: Connection) -> uuid.UUID | None:
    candidates = connection.scalars(
        text(
            """
            SELECT suite.research_suite_id
              FROM experiment.v022_research_suite suite
              JOIN lineage.artifact artifact
                ON artifact.artifact_id=suite.artifact_id
               AND artifact.status='published'
              LEFT JOIN experiment.v022_research_suite_graph_run_binding binding
                ON binding.research_suite_id=suite.research_suite_id
              LEFT JOIN workspace.v022_graph_run run
                ON run.graph_run_id=binding.graph_run_id
             WHERE binding.graph_run_id IS NULL
                OR run.status IN ('ready','running')
                OR run.status='completed' AND EXISTS (
                     SELECT 1
                       FROM experiment.v022_suite_runtime_plan plan
                       JOIN experiment.v022_portfolio_cell_work_spec spec
                         ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                       JOIN experiment.v022_portfolio_cell_runtime_result result
                         ON result.graph_work_item_id=spec.graph_work_item_id
                      WHERE plan.graph_run_id=run.graph_run_id
                        AND (NOT EXISTS (
                          SELECT 1
                            FROM experiment.v022_result_evidence_snapshot evidence
                           WHERE evidence.result_artifact_id=result.artifact_id
                        ) OR (SELECT count(*)
                                FROM experiment.v022_result_element_diagnostic diagnostic
                               WHERE diagnostic.result_artifact_id=result.artifact_id)
                             <> (SELECT count(*)
                                   FROM experiment.v022_configuration_direct_input input
                                  WHERE input.configuration_snapshot_id=
                                        result.configuration_snapshot_id))
                   )
             ORDER BY suite.created_at,suite.research_suite_id
             LIMIT 32
            """
        )
    ).all()
    for suite_id in candidates:
        locked = connection.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"),
            {"key": f"v022-suite-runtime:{suite_id}"},
        )
        if locked is True:
            return cast(uuid.UUID, suite_id)
    return None


def _latest_active_run(
    connection: Connection, research_suite_id: uuid.UUID
) -> uuid.UUID | None:
    return cast(
        uuid.UUID | None,
        connection.scalar(
            text(
                """
                SELECT run.graph_run_id
                  FROM experiment.v022_research_suite_graph_run_binding binding
                  JOIN workspace.v022_graph_run run
                    ON run.graph_run_id=binding.graph_run_id
                 WHERE binding.research_suite_id=:suite
                   AND (
                     run.status IN ('ready','running') OR
                     run.status='completed' AND EXISTS (
                       SELECT 1
                         FROM experiment.v022_suite_runtime_plan plan
                         JOIN experiment.v022_portfolio_cell_work_spec spec
                           ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                         JOIN experiment.v022_portfolio_cell_runtime_result result
                           ON result.graph_work_item_id=spec.graph_work_item_id
                        WHERE plan.graph_run_id=run.graph_run_id
                          AND (NOT EXISTS (
                            SELECT 1
                              FROM experiment.v022_result_evidence_snapshot evidence
                             WHERE evidence.result_artifact_id=result.artifact_id
                          ) OR (SELECT count(*)
                                  FROM experiment.v022_result_element_diagnostic diagnostic
                                 WHERE diagnostic.result_artifact_id=result.artifact_id)
                               <> (SELECT count(*)
                                     FROM experiment.v022_configuration_direct_input input
                                    WHERE input.configuration_snapshot_id=
                                          result.configuration_snapshot_id))
                     )
                   )
                 ORDER BY run.created_at DESC LIMIT 1
                """
            ),
            {"suite": research_suite_id},
        ),
    )


def _run_status(connection: Connection, graph_run_id: uuid.UUID) -> str:
    status = connection.scalar(
        text("SELECT status FROM workspace.v022_graph_run WHERE graph_run_id=:run"),
        {"run": graph_run_id},
    )
    if not isinstance(status, str):
        raise RuntimeError(f"v0.22 Graph Run not found: {graph_run_id}")
    return status
