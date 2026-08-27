from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import cast

from sqlalchemy import Engine, text

from style_rotation.data.bundle import BUNDLE_KEY, publish_data_bundle
from style_rotation.experiment.evaluation_cohort import (
    EvaluationCohortPublication,
    EvaluationCohortPublicationService,
    EvaluationCohortSpec,
)
from style_rotation.v022.cohort_runtime_contract import CohortRuntimeContractService
from style_rotation.v023.exact20_consumer_materialization import (
    Exact20ConsumerMaterialization,
)


@dataclass(frozen=True, slots=True)
class Exact20ConsumerEnvironment:
    data_bundle_version_id: uuid.UUID
    weekly_cohort_id: uuid.UUID
    monthly_cohort_id: uuid.UUID
    weekly_runtime_id: uuid.UUID
    monthly_runtime_id: uuid.UUID
    reused: bool


class Exact20ConsumerEnvironmentService:
    """Publish the frequency-specific execution closure for one daily Dataset.

    Asset Registry releases describe the selectable identities and remain stable.
    A daily consumer Dataset instead receives successor Cohort/Runtime artifacts;
    admission is authorized by its immutable research-channel activation and Gate.
    This avoids manufacturing a new Registry merely because one more bar arrived.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        materialization: Exact20ConsumerMaterialization,
        created_by: str,
        warmup_start: date = date(2004, 12, 31),
        evaluation_start: date = date(2007, 1, 3),
    ) -> Exact20ConsumerEnvironment:
        if not created_by.strip():
            raise ValueError("exact20 consumer environment creator is required")
        bundle_id = self._publish_data_bundle(materialization)
        existing = self._existing(materialization)
        if existing is not None:
            return Exact20ConsumerEnvironment(
                data_bundle_version_id=bundle_id,
                weekly_cohort_id=existing.weekly_cohort_id,
                monthly_cohort_id=existing.monthly_cohort_id,
                weekly_runtime_id=existing.weekly_runtime_id,
                monthly_runtime_id=existing.monthly_runtime_id,
                reused=existing.reused,
            )
        dataset = self._dataset(materialization.dataset_publication_id)
        if not (dataset["coverage_start"] <= warmup_start < evaluation_start):
            raise ValueError("consumer Dataset does not cover the frozen warmup range")

        cohorts: dict[str, EvaluationCohortPublication] = {}
        service = EvaluationCohortPublicationService(self._engine)
        for frequency in ("weekly", "monthly"):
            key = f"us_etf_exact20_{frequency}"
            cohorts[frequency] = service.publish(
                EvaluationCohortSpec(
                    cohort_key=key,
                    version_number=self._next_cohort_version(key),
                    research_tier="rankable_research",
                    frequency=frequency,
                    universe_history_id=materialization.universe_history_id,
                    dataset_publication_id=materialization.dataset_publication_id,
                    benchmark_dataset_publication_id=(materialization.dataset_publication_id),
                    security_market_quality_report_id=(materialization.quality_report_id),
                    calendar_version_id=materialization.calendar_version_id,
                    warmup_start=warmup_start,
                    evaluation_start=evaluation_start,
                    evaluation_end=dataset["coverage_end"],
                    cost_bps_per_side=Decimal("5"),
                    created_by=created_by,
                    deterministic_artifact_id=True,
                )
            )

        runtime_service = CohortRuntimeContractService(self._engine)
        weekly = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["weekly"].evaluation_cohort_version_id,
            dataset_gate_assessment_id=(materialization.gate.dataset_gate_assessment_id),
            created_by=created_by,
            deterministic_artifact_id=True,
        )
        monthly = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["monthly"].evaluation_cohort_version_id,
            dataset_gate_assessment_id=(materialization.gate.dataset_gate_assessment_id),
            created_by=created_by,
            deterministic_artifact_id=True,
        )
        return Exact20ConsumerEnvironment(
            data_bundle_version_id=bundle_id,
            weekly_cohort_id=weekly.evaluation_cohort_version_id,
            monthly_cohort_id=monthly.evaluation_cohort_version_id,
            weekly_runtime_id=weekly.evaluation_cohort_runtime_contract_id,
            monthly_runtime_id=monthly.evaluation_cohort_runtime_contract_id,
            reused=(
                cohorts["weekly"].reused
                and cohorts["monthly"].reused
                and weekly.reused
                and monthly.reused
            ),
        )

    def _existing(
        self, materialization: Exact20ConsumerMaterialization
    ) -> Exact20ConsumerEnvironment | None:
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        "SELECT cohort.frequency,cohort.evaluation_cohort_version_id,"
                        "runtime.evaluation_cohort_runtime_contract_id FROM "
                        "experiment.v022_evaluation_cohort_version cohort JOIN "
                        "lineage.artifact cohort_artifact ON cohort_artifact.artifact_id="
                        "cohort.artifact_id AND cohort_artifact.status='published' JOIN "
                        "experiment.v022_evaluation_cohort_runtime_contract runtime ON "
                        "runtime.evaluation_cohort_version_id="
                        "cohort.evaluation_cohort_version_id AND "
                        "runtime.dataset_gate_assessment_id=:gate JOIN lineage.artifact "
                        "runtime_artifact ON runtime_artifact.artifact_id=runtime.artifact_id "
                        "AND runtime_artifact.status='published' WHERE "
                        "cohort.dataset_publication_id=:dataset AND "
                        "cohort.benchmark_dataset_publication_id=:dataset AND "
                        "cohort.universe_history_id=:history AND "
                        "cohort.security_market_quality_report_id=:quality AND "
                        "cohort.calendar_version_id=:calendar AND cohort.cohort_key IN "
                        "('us_etf_exact20_weekly','us_etf_exact20_monthly') ORDER BY "
                        "cohort.version_number DESC"
                    ),
                    {
                        "gate": materialization.gate.dataset_gate_assessment_id,
                        "dataset": materialization.dataset_publication_id,
                        "history": materialization.universe_history_id,
                        "quality": materialization.quality_report_id,
                        "calendar": materialization.calendar_version_id,
                    },
                )
                .mappings()
                .all()
            )
        by_frequency = {str(row["frequency"]): row for row in rows}
        if set(by_frequency) != {"weekly", "monthly"}:
            return None
        return Exact20ConsumerEnvironment(
            data_bundle_version_id=cast(uuid.UUID, self._existing_bundle_id(materialization)),
            weekly_cohort_id=by_frequency["weekly"]["evaluation_cohort_version_id"],
            monthly_cohort_id=by_frequency["monthly"]["evaluation_cohort_version_id"],
            weekly_runtime_id=by_frequency["weekly"]["evaluation_cohort_runtime_contract_id"],
            monthly_runtime_id=by_frequency["monthly"]["evaluation_cohort_runtime_contract_id"],
            reused=True,
        )

    def _publish_data_bundle(self, materialization: Exact20ConsumerMaterialization) -> uuid.UUID:
        """Bind the daily market projection to the published cash/calendar closure."""

        existing = self._existing_bundle_id(materialization, required=False)
        if existing is not None:
            return existing
        with self._engine.connect() as connection:
            inputs = (
                connection.execute(
                    text(
                        "SELECT calendar.artifact_id AS calendar_artifact,"
                        "(SELECT dataset.artifact_id FROM data.dataset_publication dataset "
                        " JOIN lineage.artifact artifact ON artifact.artifact_id="
                        "dataset.artifact_id AND artifact.status='published' WHERE "
                        "dataset.dataset_key='dgs3mo_canonical' ORDER BY "
                        "dataset.version_number DESC LIMIT 1) AS rate_artifact,"
                        "(SELECT dataset.artifact_id FROM data.dataset_publication dataset "
                        " JOIN lineage.artifact artifact ON artifact.artifact_id="
                        "dataset.artifact_id AND artifact.status='published' WHERE "
                        "dataset.dataset_key='dgs3mo_reserve_return' ORDER BY "
                        "dataset.version_number DESC LIMIT 1) AS reserve_artifact "
                        "FROM catalog.calendar_version calendar JOIN lineage.artifact artifact "
                        "ON artifact.artifact_id=calendar.artifact_id AND "
                        "artifact.status='published' WHERE calendar.calendar_version_id=:calendar"
                    ),
                    {"calendar": materialization.calendar_version_id},
                )
                .mappings()
                .one_or_none()
            )
            version_number = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(MAX(version.version_number),0)+1 FROM "
                        "data.data_bundle_version version JOIN "
                        "data.data_bundle_definition definition ON "
                        "definition.data_bundle_definition_id="
                        "version.data_bundle_definition_id WHERE "
                        "definition.bundle_key=:bundle_key"
                    ),
                    {"bundle_key": BUNDLE_KEY},
                )
            )
        if inputs is None or any(
            inputs[key] is None
            for key in ("calendar_artifact", "rate_artifact", "reserve_artifact")
        ):
            raise ValueError("exact20 consumer Data Bundle inputs are incomplete")
        _definition, version = publish_data_bundle(
            self._engine,
            materialization.dataset_artifact_id,
            inputs["rate_artifact"],
            inputs["reserve_artifact"],
            inputs["calendar_artifact"],
            version_number=version_number,
            market_dataset_key="us_etf_daily_market_exact20",
            deterministic_ids=True,
        )
        with self._engine.connect() as connection:
            bundle_id = connection.scalar(
                text(
                    "SELECT data_bundle_version_id FROM data.data_bundle_version "
                    "WHERE artifact_id=:artifact"
                ),
                {"artifact": version.artifact_id},
            )
        if bundle_id is None:
            raise ValueError("exact20 consumer Data Bundle identity is missing")
        return cast(uuid.UUID, bundle_id)

    def _existing_bundle_id(
        self,
        materialization: Exact20ConsumerMaterialization,
        *,
        required: bool = True,
    ) -> uuid.UUID | None:
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        "SELECT DISTINCT version.data_bundle_version_id FROM "
                        "data.data_bundle_version version JOIN lineage.artifact artifact "
                        "ON artifact.artifact_id=version.artifact_id AND "
                        "artifact.status='published' JOIN data.data_bundle_member market "
                        "ON market.data_bundle_version_id=version.data_bundle_version_id AND "
                        "market.role='canonical_market' AND "
                        "market.dataset_publication_id=:dataset JOIN "
                        "data.data_bundle_member calendar ON "
                        "calendar.data_bundle_version_id=version.data_bundle_version_id AND "
                        "calendar.role='trading_calendar' AND "
                        "calendar.calendar_version_id=:calendar JOIN "
                        "data.data_bundle_member reserve ON "
                        "reserve.data_bundle_version_id=version.data_bundle_version_id AND "
                        "reserve.role='reserve_return' JOIN data.data_bundle_member rate ON "
                        "rate.data_bundle_version_id=version.data_bundle_version_id AND "
                        "rate.role='canonical_rate' WHERE reserve.dataset_publication_id=("
                        "SELECT dataset.dataset_publication_id FROM "
                        "data.dataset_publication dataset JOIN lineage.artifact current_artifact "
                        "ON current_artifact.artifact_id=dataset.artifact_id AND "
                        "current_artifact.status='published' WHERE "
                        "dataset.dataset_key='dgs3mo_reserve_return' ORDER BY "
                        "dataset.version_number DESC LIMIT 1) AND "
                        "rate.dataset_publication_id=(SELECT dataset.dataset_publication_id "
                        "FROM data.dataset_publication dataset JOIN lineage.artifact "
                        "current_artifact ON current_artifact.artifact_id=dataset.artifact_id "
                        "AND current_artifact.status='published' WHERE "
                        "dataset.dataset_key='dgs3mo_canonical' ORDER BY "
                        "dataset.version_number DESC LIMIT 1)"
                    ),
                    {
                        "dataset": materialization.dataset_publication_id,
                        "calendar": materialization.calendar_version_id,
                    },
                )
                .scalars()
                .all()
            )
        if len(rows) > 1:
            raise ValueError("exact20 consumer Data Bundle identity is ambiguous")
        if rows:
            return cast(uuid.UUID, rows[0])
        if required:
            raise LookupError("exact20 consumer Data Bundle was not found")
        return None

    def _dataset(self, dataset_id: uuid.UUID) -> dict[str, date]:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT coverage_start,coverage_end FROM data.dataset_publication "
                        "WHERE dataset_publication_id=:dataset"
                    ),
                    {"dataset": dataset_id},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise LookupError("exact20 consumer Dataset was not found")
        return {
            "coverage_start": row["coverage_start"],
            "coverage_end": row["coverage_end"],
        }

    def _next_cohort_version(self, key: str) -> int:
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT COALESCE(MAX(version_number),0)+1 FROM "
                    "experiment.v022_evaluation_cohort_version WHERE cohort_key=:key"
                ),
                {"key": key},
            )
        return int(value)
