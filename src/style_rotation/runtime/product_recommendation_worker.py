from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Literal, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.config.current_release import current_release_manifest
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.product.current_recommendation import (
    CurrentProductRecommendationPublicationService,
    RecommendationWorkClaim,
    RecommendationWorkLedger,
)
from style_rotation.runtime.database_failure import (
    bounded_exception_message,
    classify_database_failure,
)
from style_rotation.runtime.model_migration import require_current_model_registry_path
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.product_input_refresh import ProductInputRefreshService
from style_rotation.runtime.product_runtime_worker import ProductRuntimeWorker

_RUNTIME_VERSION = "v023-product-recommendation-runtime-3"
_LEASE_SECONDS = 3600
_LEASE_REFRESH_SECONDS = 30.0
_MAX_RECOMMENDATION_ATTEMPTS = 5
_MAX_RETRY_SECONDS = 3600
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProductRecommendationWorkerOutcome:
    status: Literal["idle", "completed", "failed"]
    product_enrollment_id: uuid.UUID | None = None
    cadence_session: date | None = None
    product_recommendation_id: uuid.UUID | None = None
    source_kind: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _BootstrapContext:
    product_enrollment_id: uuid.UUID
    configuration_snapshot_id: uuid.UUID
    compiled_research_graph_id: uuid.UUID
    decision_session_id: uuid.UUID
    session_date: date
    decision_cutoff_at: datetime
    dataset_gate_assessment_id: uuid.UUID
    dataset_channel_activation_id: uuid.UUID | None
    dataset_channel_activation_artifact_id: uuid.UUID | None
    product_input_snapshot_id: uuid.UUID | None
    product_runtime_execution_id: uuid.UUID | None


class _RecommendationLeaseKeeper:
    """Continuously preserve one fenced Recommendation claim during long reads."""

    def __init__(
        self,
        ledger: RecommendationWorkLedger,
        claim: RecommendationWorkClaim,
    ) -> None:
        self._ledger = ledger
        self._claim = claim
        self._stop = Event()
        self._errors: list[Exception] = []
        self._thread = Thread(
            target=self._refresh,
            name=f"recommendation-lease-{claim.recommendation_attempt_id}",
            daemon=True,
        )

    def __enter__(self) -> _RecommendationLeaseKeeper:
        self._renew()
        self._thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self._stop.set()
        self._thread.join()
        if exc_type is None:
            self.require_owned()

    def _renew(self) -> None:
        self._ledger.renew(
            self._claim,
            now=datetime.now(UTC),
            lease_seconds=_LEASE_SECONDS,
        )

    def _refresh(self) -> None:
        while not self._stop.wait(_LEASE_REFRESH_SECONDS):
            try:
                self._renew()
            except Exception as error:  # pragma: no cover - database failure path
                self._errors.append(error)
                return

    def require_owned(self) -> None:
        if self._errors:
            raise RuntimeError("Recommendation work lease was lost") from self._errors[0]


class ProductRecommendationWorker:
    """Recoverably publish current Product Recommendations outside read requests."""

    def __init__(
        self,
        engine: Engine,
        *,
        payload_directory: str | Path,
        worker_key: str,
    ) -> None:
        if not worker_key.strip():
            raise ValueError("Current Product Recommendation worker key is required")
        self._engine = engine
        self._worker_key = worker_key.strip()
        object_root = Path(payload_directory).resolve()
        self._runtime = ProductRuntimeWorker(
            engine,
            object_store=LocalPayloadObjectStore(object_root),
            object_root=object_root,
            model_registry_path=require_current_model_registry_path(),
        )
        self._inputs = ProductInputRefreshService(engine)
        self._publications = CurrentProductRecommendationPublicationService(engine)
        self._ledger = RecommendationWorkLedger(engine)

    def enqueue_due(self, *, observed_at: datetime) -> int:
        if observed_at.tzinfo is None:
            raise ValueError("Recommendation discovery time must be timezone-aware")
        candidates: list[tuple[uuid.UUID, date, str, datetime]] = []
        with self._engine.connect() as connection:
            candidates.extend(_completed_oos_candidates(connection, observed_at))
            candidates.extend(_bootstrap_candidates(connection, observed_at))
        for enrollment_id, session, source_kind, available_at in candidates:
            self._ledger.enqueue(
                product_enrollment_id=enrollment_id,
                cadence_session=session,
                source_kind=cast(
                    Literal["bootstrap_research", "completed_oos_decision"],
                    source_kind,
                ),
                available_at=available_at,
            )
        return len(candidates)

    def run_once(
        self, *, observed_at: datetime | None = None
    ) -> ProductRecommendationWorkerOutcome:
        known_at = observed_at or datetime.now(UTC)
        if known_at.tzinfo is None:
            raise ValueError("Recommendation worker time must be timezone-aware")
        claim = self._ledger.claim(
            worker_key=self._worker_key,
            now=known_at,
            max_attempts=_MAX_RECOMMENDATION_ATTEMPTS,
        )
        if claim is None:
            return ProductRecommendationWorkerOutcome("idle")
        try:
            with _RecommendationLeaseKeeper(self._ledger, claim) as lease:
                runtime_id, decision_id = self._resolve_runtime(claim, known_at=known_at)
                lease.require_owned()
                publication = self._publications.publish_from_runtime(
                    product_runtime_execution_id=runtime_id,
                    source_kind=claim.source_kind,
                    source_product_decision_id=decision_id,
                )
                lease.require_owned()
                completed_at = datetime.now(UTC)
                self._publications.activate(
                    publication,
                    effective_at=completed_at,
                    activation_reason=f"{claim.source_kind}_work_succeeded",
                )
                lease.require_owned()
            self._ledger.succeed(
                claim,
                recommendation_id=publication.product_recommendation_id,
                completed_at=completed_at,
            )
            return ProductRecommendationWorkerOutcome(
                "completed",
                claim.product_enrollment_id,
                claim.cadence_session,
                publication.product_recommendation_id,
                claim.source_kind,
            )
        except Exception as error:
            failure = classify_database_failure(error)
            code = failure.code if failure is not None else f"{type(error).__name__}"
            retryable = failure.retryable if failure is not None else False
            failed_at = datetime.now(UTC)
            retry_delay = min(
                _MAX_RETRY_SECONDS,
                30 * (2 ** max(0, claim.attempt_number - 1)),
            )
            retry_at = (
                failed_at
                if failure is not None and failure.halt_worker and retryable
                else failed_at + timedelta(seconds=retry_delay)
            )
            _LOGGER.exception(
                "Recommendation work failed",
                extra={
                    "recommendation_work_item_id": str(
                        claim.recommendation_work_item_id
                    ),
                    "recommendation_attempt_id": str(claim.recommendation_attempt_id),
                    "root_cause_code": code,
                },
            )
            try:
                self._ledger.fail(
                    claim,
                    root_cause_code=code,
                    root_cause_document={
                        "message": bounded_exception_message(error),
                        "sqlstate": failure.sqlstate if failure is not None else None,
                        "retryable": retryable,
                        "max_attempts": _MAX_RECOMMENDATION_ATTEMPTS,
                        "attempt_number": claim.attempt_number,
                        "source_kind": claim.source_kind,
                        "cadence_session": claim.cadence_session.isoformat(),
                    },
                    failed_at=failed_at,
                    retry_at=retry_at,
                )
            except ValueError:
                code = "recommendation_claim_fence_lost"
            if failure is not None:
                # Let the process-level worker apply the shared database policy.
                # Capacity failures are persisted above, then fail closed instead
                # of being hidden by a superficially green heartbeat.
                raise
            return ProductRecommendationWorkerOutcome(
                "failed",
                claim.product_enrollment_id,
                claim.cadence_session,
                None,
                claim.source_kind,
                f"{code}: {error}",
            )

    def _resolve_runtime(
        self, claim: RecommendationWorkClaim, *, known_at: datetime
    ) -> tuple[uuid.UUID, uuid.UUID | None]:
        with self._engine.connect() as connection:
            active = connection.scalar(
                text(
                    """
                    SELECT coalesce((
                      SELECT event.to_lifecycle
                        FROM product.v022_enrollment_lifecycle_event event
                       WHERE event.product_enrollment_id=:enrollment
                         AND event.effective_at<=:known_at
                       ORDER BY event.effective_at DESC,event.sequence_number DESC LIMIT 1
                    ),'active')='active'
                    """
                ),
                {
                    "enrollment": claim.product_enrollment_id,
                    "known_at": known_at,
                },
            )
        if active is not True:
            raise RuntimeError("Product lifecycle is not active")
        if claim.source_kind == "completed_oos_decision":
            with self._engine.connect() as connection:
                row = (
                    connection.execute(
                        text(
                            """
                            SELECT decision.product_decision_id,
                                   binding.product_runtime_execution_id
                              FROM product.v022_product_decision decision
                              JOIN product.v022_decision_schedule_session session
                                ON session.decision_session_id=decision.decision_session_id
                              JOIN product.v022_product_decision_runtime_binding binding
                                ON binding.product_decision_id=decision.product_decision_id
                             WHERE decision.product_enrollment_id=:enrollment
                               AND session.session_date=:session
                               AND decision.decision_status='completed'
                               AND decision.oos_eligible
                            """
                        ),
                        {
                            "enrollment": claim.product_enrollment_id,
                            "session": claim.cadence_session,
                        },
                    )
                    .mappings()
                    .one()
                )
            return row["product_runtime_execution_id"], row["product_decision_id"]

        with self._engine.connect() as connection:
            context = _bootstrap_context(connection, claim, known_at=known_at)
        input_id = context.product_input_snapshot_id
        if input_id is None:
            snapshot = self._inputs.prepare(
                product_enrollment_id=context.product_enrollment_id,
                decision_session_id=context.decision_session_id,
                dataset_gate_assessment_id=context.dataset_gate_assessment_id,
                actor_key=f"{self._worker_key}:bootstrap-input",
                dataset_channel_activation_id=context.dataset_channel_activation_id,
                dataset_channel_activation_artifact_id=(
                    context.dataset_channel_activation_artifact_id
                ),
                input_purpose="bootstrap_research",
            )
            input_id = snapshot.product_input_snapshot_id
        runtime_id = context.product_runtime_execution_id
        if runtime_id is None:
            environment = sha256_hexdigest(
                {"contract_version": "v0.23.0", "runtime": _RUNTIME_VERSION}
            )
            runtime = self._runtime.execute(
                product_input_snapshot_id=input_id,
                product_enrollment_id=context.product_enrollment_id,
                configuration_snapshot_id=context.configuration_snapshot_id,
                compiled_research_graph_id=context.compiled_research_graph_id,
                decision_session_id=context.decision_session_id,
                decision_date=context.session_date,
                decision_cutoff_at=context.decision_cutoff_at,
                actor_key=f"{self._worker_key}:bootstrap-runtime",
                runtime_version=_RUNTIME_VERSION,
                environment_fingerprint=environment,
            )
            runtime_id = runtime.runtime_binding.product_runtime_execution_id
        return runtime_id, None


def _completed_oos_candidates(
    connection: Connection, observed_at: datetime
) -> list[tuple[uuid.UUID, date, str, datetime]]:
    rows = connection.execute(
        text(
            """
            SELECT decision.product_enrollment_id,session.session_date,
                   greatest(decision_artifact.published_at,session.decision_cutoff_at)
                     AS available_at
              FROM product.v022_product_decision decision
              JOIN lineage.artifact decision_artifact
                ON decision_artifact.artifact_id=decision.artifact_id
               AND decision_artifact.status='published'
              JOIN product.v022_decision_schedule_session session
                ON session.decision_session_id=decision.decision_session_id
              JOIN product.v022_product_enrollment enrollment
                ON enrollment.product_enrollment_id=decision.product_enrollment_id
              LEFT JOIN LATERAL (
                SELECT event.to_lifecycle
                  FROM product.v022_enrollment_lifecycle_event event
                 WHERE event.product_enrollment_id=enrollment.product_enrollment_id
                   AND event.effective_at<=:observed_at
                 ORDER BY event.effective_at DESC,event.sequence_number DESC LIMIT 1
              ) lifecycle ON true
             WHERE decision.decision_status='completed' AND decision.oos_eligible
               AND enrollment.created_at>=:active_instance_started_at
               AND coalesce(lifecycle.to_lifecycle,'active')='active'
               AND NOT EXISTS (
                 SELECT 1 FROM product.v023_product_recommendation recommendation
                  WHERE recommendation.source_product_decision_id=decision.product_decision_id
               )
            """
        ),
        {
            "observed_at": observed_at,
            "active_instance_started_at": (
                current_release_manifest().active_instance_started_at
            ),
        },
    ).mappings()
    return [
        (
            row["product_enrollment_id"],
            row["session_date"],
            "completed_oos_decision",
            row["available_at"],
        )
        for row in rows
    ]


def _bootstrap_candidates(
    connection: Connection, observed_at: datetime
) -> list[tuple[uuid.UUID, date, str, datetime]]:
    rows = connection.execute(
        text(
            """
            SELECT enrollment.product_enrollment_id,prior.session_date,
                   greatest(prior.decision_cutoff_at,activation.activated_at)
                     AS available_at
              FROM product.v022_product_enrollment enrollment
              JOIN product.v022_decision_schedule_session first_session
                ON first_session.decision_session_id=
                   enrollment.first_eligible_decision_session_id
              JOIN LATERAL (
                SELECT session.decision_session_id,session.session_date,
                       session.decision_cutoff_at
                  FROM product.v022_decision_schedule_session session
                 WHERE session.decision_schedule_version_id=
                       enrollment.decision_schedule_version_id
                    AND session.ordinal<first_session.ordinal
                   AND session.decision_cutoff_at<=:observed_at
                 ORDER BY session.ordinal DESC LIMIT 1
              ) prior ON true
              JOIN product.v022_product_data_disclosure disclosure
                ON disclosure.execution_version_id=enrollment.execution_version_id
              JOIN data.v022_dataset_gate_assessment baseline_gate
                ON baseline_gate.dataset_gate_assessment_id=
                   disclosure.dataset_gate_assessment_id
              JOIN data.dataset_publication baseline_dataset
                ON baseline_dataset.dataset_publication_id=
                   baseline_gate.dataset_publication_id
              JOIN catalog.universe_history baseline_history
                ON baseline_history.universe_history_id=baseline_gate.universe_history_id
              JOIN catalog.calendar_version baseline_calendar
                ON baseline_calendar.calendar_version_id=baseline_gate.calendar_version_id
              JOIN experiment.v022_evaluation_cohort_version cohort
                ON cohort.evaluation_cohort_version_id=
                   disclosure.evaluation_cohort_version_id
              JOIN LATERAL (
                SELECT candidate.dataset_gate_assessment_id,
                       current_activation.dataset_channel_activation_id,
                       current_activation.activation_artifact_id,
                       current_activation.activated_at
                  FROM data.v023_dataset_channel_activation current_activation
                  JOIN data.v022_dataset_gate_assessment candidate
                    ON candidate.dataset_gate_assessment_id=
                       current_activation.gate_assessment_id
                  JOIN data.dataset_publication dataset
                    ON dataset.dataset_publication_id=candidate.dataset_publication_id
                  JOIN lineage.artifact activation_artifact
                    ON activation_artifact.artifact_id=
                       current_activation.activation_artifact_id
                   AND activation_artifact.status='published'
                  JOIN lineage.artifact candidate_artifact
                    ON candidate_artifact.artifact_id=candidate.artifact_id
                   AND candidate_artifact.status='published'
                  JOIN lineage.artifact dataset_artifact
                    ON dataset_artifact.artifact_id=dataset.artifact_id
                   AND dataset_artifact.status='published'
                  JOIN catalog.universe_history history
                    ON history.universe_history_id=candidate.universe_history_id
                  JOIN catalog.calendar_version calendar
                    ON calendar.calendar_version_id=candidate.calendar_version_id
                 WHERE current_activation.channel_key='product_consumable'
                   AND current_activation.dataset_key=baseline_dataset.dataset_key
                   AND candidate.product_eligibility<>'ineligible'
                   AND candidate.blocker_count=0
                   AND dataset.dataset_kind='canonical'
                   AND dataset.value_kind='daily_bar'
                   AND history.universe_methodology_id=
                       baseline_history.universe_methodology_id
                   AND calendar.calendar_definition_id=
                       baseline_calendar.calendar_definition_id
                   AND candidate.assessed_coverage_start<=cohort.warmup_start
                   AND dataset.coverage_start<=cohort.warmup_start
                   AND dataset.coverage_end>=prior.session_date
                   AND calendar.coverage_start<=cohort.warmup_start
                   AND calendar.coverage_end>=prior.session_date
                   AND current_activation.activated_at<=:observed_at
                 ORDER BY current_activation.sequence_number DESC LIMIT 1
              ) activation ON true
              LEFT JOIN LATERAL (
                SELECT event.to_lifecycle
                  FROM product.v022_enrollment_lifecycle_event event
                 WHERE event.product_enrollment_id=enrollment.product_enrollment_id
                   AND event.effective_at<=:observed_at
                 ORDER BY event.effective_at DESC,event.sequence_number DESC LIMIT 1
              ) lifecycle ON true
             WHERE coalesce(lifecycle.to_lifecycle,'active')='active'
               AND enrollment.created_at>=:active_instance_started_at
               AND NOT EXISTS (
                 SELECT 1 FROM product.v023_product_recommendation recommendation
                  WHERE recommendation.product_enrollment_id=
                        enrollment.product_enrollment_id
               )
               AND NOT EXISTS (
                 SELECT 1 FROM product.v022_product_decision decision
                  WHERE decision.product_enrollment_id=enrollment.product_enrollment_id
                    AND decision.decision_status='completed' AND decision.oos_eligible
               )
            """
        ),
        {
            "observed_at": observed_at,
            "active_instance_started_at": (
                current_release_manifest().active_instance_started_at
            ),
        },
    ).mappings()
    return [
        (
            row["product_enrollment_id"],
            row["session_date"],
            "bootstrap_research",
            row["available_at"],
        )
        for row in rows
    ]


def _bootstrap_context(
    connection: Connection,
    claim: RecommendationWorkClaim,
    *,
    known_at: datetime,
) -> _BootstrapContext:
    if known_at.tzinfo is None:
        raise ValueError("Recommendation bootstrap context time must be timezone-aware")
    row: RowMapping = (
        connection.execute(
            text(
                """
                SELECT enrollment.product_enrollment_id,
                       execution.configuration_snapshot_id,
                       configuration.compiled_research_graph_id,
                       session.decision_session_id,session.session_date,
                       session.decision_cutoff_at,
                       activation.gate_assessment_id,
                       activation.dataset_channel_activation_id,
                       activation.activation_artifact_id,
                       input.product_input_snapshot_id,
                       input_artifact.artifact_id AS input_artifact,
                       runtime.product_runtime_execution_id,
                       runtime_artifact.artifact_id AS runtime_artifact
                  FROM product.v022_product_enrollment enrollment
                  JOIN product.v022_execution_version execution
                    ON execution.execution_version_id=enrollment.execution_version_id
                  JOIN experiment.v022_research_configuration_snapshot configuration
                    ON configuration.configuration_snapshot_id=
                       execution.configuration_snapshot_id
                  JOIN product.v022_decision_schedule_session session
                    ON session.decision_schedule_version_id=
                       enrollment.decision_schedule_version_id
                   AND session.session_date=:session
                  JOIN product.v022_product_data_disclosure disclosure
                    ON disclosure.execution_version_id=enrollment.execution_version_id
                  JOIN data.v022_dataset_gate_assessment baseline_gate
                    ON baseline_gate.dataset_gate_assessment_id=
                       disclosure.dataset_gate_assessment_id
                  JOIN data.dataset_publication baseline_dataset
                    ON baseline_dataset.dataset_publication_id=
                       baseline_gate.dataset_publication_id
                  JOIN catalog.universe_history baseline_history
                    ON baseline_history.universe_history_id=
                       baseline_gate.universe_history_id
                  JOIN catalog.calendar_version baseline_calendar
                    ON baseline_calendar.calendar_version_id=
                       baseline_gate.calendar_version_id
                  JOIN experiment.v022_evaluation_cohort_version cohort
                    ON cohort.evaluation_cohort_version_id=
                       disclosure.evaluation_cohort_version_id
                  JOIN LATERAL (
                    SELECT current_activation.gate_assessment_id,
                           current_activation.dataset_channel_activation_id,
                           current_activation.activation_artifact_id
                      FROM data.v023_dataset_channel_activation current_activation
                      JOIN data.v022_dataset_gate_assessment candidate
                        ON candidate.dataset_gate_assessment_id=
                           current_activation.gate_assessment_id
                      JOIN data.dataset_publication dataset
                        ON dataset.dataset_publication_id=
                           candidate.dataset_publication_id
                      JOIN lineage.artifact activation_artifact
                        ON activation_artifact.artifact_id=
                           current_activation.activation_artifact_id
                       AND activation_artifact.status='published'
                      JOIN lineage.artifact candidate_artifact
                        ON candidate_artifact.artifact_id=candidate.artifact_id
                       AND candidate_artifact.status='published'
                      JOIN lineage.artifact dataset_artifact
                        ON dataset_artifact.artifact_id=dataset.artifact_id
                       AND dataset_artifact.status='published'
                      JOIN catalog.universe_history history
                        ON history.universe_history_id=candidate.universe_history_id
                      JOIN catalog.calendar_version calendar
                        ON calendar.calendar_version_id=candidate.calendar_version_id
                     WHERE current_activation.channel_key='product_consumable'
                       AND current_activation.activated_at<=:known_at
                       AND current_activation.dataset_key=baseline_dataset.dataset_key
                       AND candidate.product_eligibility<>'ineligible'
                       AND candidate.blocker_count=0
                       AND dataset.dataset_kind='canonical'
                       AND dataset.value_kind='daily_bar'
                       AND history.universe_methodology_id=
                           baseline_history.universe_methodology_id
                       AND calendar.calendar_definition_id=
                           baseline_calendar.calendar_definition_id
                       AND candidate.assessed_coverage_start<=cohort.warmup_start
                       AND dataset.coverage_start<=cohort.warmup_start
                       AND dataset.coverage_end>=session.session_date
                       AND calendar.coverage_start<=cohort.warmup_start
                       AND calendar.coverage_end>=session.session_date
                     ORDER BY current_activation.sequence_number DESC LIMIT 1
                  ) activation ON true
                  LEFT JOIN product.v022_product_input_snapshot input
                    ON input.product_enrollment_id=enrollment.product_enrollment_id
                   AND input.decision_session_id=session.decision_session_id
                   AND input.snapshot_document->>'input_purpose'='bootstrap_research'
                  LEFT JOIN lineage.artifact input_artifact
                    ON input_artifact.artifact_id=input.artifact_id
                   AND input_artifact.status='published'
                  LEFT JOIN LATERAL (
                    SELECT candidate.product_runtime_execution_id,
                           candidate.artifact_id
                      FROM product.v022_product_runtime_execution candidate
                     WHERE candidate.product_input_snapshot_id=
                           input.product_input_snapshot_id
                       AND EXISTS (
                         SELECT 1 FROM product.v022_product_runtime_stage stage
                          WHERE stage.product_runtime_execution_id=
                                candidate.product_runtime_execution_id
                            AND stage.stage_kind='aggregation'
                       )
                       AND EXISTS (
                         SELECT 1 FROM product.v022_product_runtime_stage stage
                          WHERE stage.product_runtime_execution_id=
                                candidate.product_runtime_execution_id
                            AND stage.stage_kind='strategy'
                       )
                       AND EXISTS (
                         SELECT 1 FROM product.v022_product_runtime_stage stage
                          WHERE stage.product_runtime_execution_id=
                                candidate.product_runtime_execution_id
                            AND stage.stage_kind='merge'
                       )
                     ORDER BY candidate.created_at DESC LIMIT 1
                  ) runtime ON true
                  LEFT JOIN lineage.artifact runtime_artifact
                    ON runtime_artifact.artifact_id=runtime.artifact_id
                   AND runtime_artifact.status='published'
                 WHERE enrollment.product_enrollment_id=:enrollment
                 ORDER BY activation.dataset_channel_activation_id DESC LIMIT 1
                """
            ),
            {
                "enrollment": claim.product_enrollment_id,
                "session": claim.cadence_session,
                "known_at": known_at.astimezone(UTC),
            },
        )
        .mappings()
        .one()
    )
    return _BootstrapContext(
        row["product_enrollment_id"],
        row["configuration_snapshot_id"],
        row["compiled_research_graph_id"],
        row["decision_session_id"],
        row["session_date"],
        row["decision_cutoff_at"],
        row["gate_assessment_id"],
        row["dataset_channel_activation_id"],
        row["activation_artifact_id"],
        row["product_input_snapshot_id"] if row["input_artifact"] is not None else None,
        row["product_runtime_execution_id"] if row["runtime_artifact"] is not None else None,
    )
