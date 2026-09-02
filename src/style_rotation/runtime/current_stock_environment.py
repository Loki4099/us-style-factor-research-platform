from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from sqlalchemy import Engine, text

from style_rotation.experiment.cohort_runtime import (
    CohortRuntimeContractPublication,
    CohortRuntimeContractService,
)
from style_rotation.experiment.evaluation_cohort import (
    EvaluationCohortPublication,
    EvaluationCohortPublicationService,
    EvaluationCohortSpec,
)


@dataclass(frozen=True, slots=True)
class CurrentStockFrequencyEnvironment:
    cohort: EvaluationCohortPublication
    runtime: CohortRuntimeContractPublication


def _cohort_publication_version(
    dataset_version: int, latest_version: int | None
) -> int:
    return max(dataset_version, (latest_version or 0) + 1)


def publish_current_stock_environment(
    engine: Engine,
    *,
    dataset_publication_id: uuid.UUID,
    dataset_gate_assessment_id: uuid.UUID,
    created_by: str,
) -> dict[str, CurrentStockFrequencyEnvironment]:
    """Publish weekly/monthly Cohorts for one activated stock overlay.

    The immutable evaluation window and benchmark are inherited from the newest
    rankable Cohort of the overlay's frozen base Dataset.  Market observations
    are still read through the base-plus-overlay contract by the Cohort service.
    """

    if not created_by.strip():
        raise ValueError("Current stock environment publisher is required")
    with engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT dataset.version_number,dataset.calendar_version_id,
                       dataset.coverage_start,dataset.coverage_end,
                       gate.universe_history_id,
                       gate.security_market_quality_report_id,
                       gate.ranking_eligibility,gate.product_eligibility,
                       template.benchmark_dataset_publication_id,
                       template.warmup_start,template.evaluation_start,
                       template.evaluation_end,template.cost_bps_per_side
                  FROM data.dataset_publication dataset
                  JOIN data.v023_dataset_overlay_binding overlay
                    ON overlay.overlay_dataset_publication_id=
                       dataset.dataset_publication_id
                  JOIN data.v022_dataset_gate_assessment gate
                    ON gate.dataset_gate_assessment_id=:gate
                   AND gate.dataset_publication_id=dataset.dataset_publication_id
                  JOIN LATERAL (
                       SELECT cohort.benchmark_dataset_publication_id,
                              cohort.warmup_start,cohort.evaluation_start,
                              cohort.evaluation_end,cohort.cost_bps_per_side
                         FROM experiment.v022_evaluation_cohort_version cohort
                         JOIN lineage.artifact artifact
                           ON artifact.artifact_id=cohort.artifact_id
                          AND artifact.status='published'
                        WHERE cohort.dataset_publication_id=
                              overlay.base_dataset_publication_id
                          AND cohort.research_tier='rankable_research'
                        ORDER BY cohort.version_number DESC,
                                 cohort.created_at DESC
                        LIMIT 1
                  ) template ON TRUE
                 WHERE dataset.dataset_publication_id=:dataset
                """
            ),
            {
                "dataset": dataset_publication_id,
                "gate": dataset_gate_assessment_id,
            },
        ).mappings().one_or_none()
    if row is None:
        raise LookupError("Current stock overlay environment inputs were not found")
    if row["ranking_eligibility"] != "rankable_research":
        raise ValueError("Current stock overlay Gate is not rankable")
    if row["product_eligibility"] not in {"eligible", "eligible_with_warnings"}:
        raise ValueError("Current stock overlay Gate is not Product eligible")
    if (
        row["coverage_start"] > row["warmup_start"]
        or row["coverage_end"] < row["evaluation_end"]
    ):
        raise ValueError("Current stock overlay does not cover the inherited evaluation window")

    cohort_service = EvaluationCohortPublicationService(engine)
    runtime_service = CohortRuntimeContractService(engine)
    result: dict[str, CurrentStockFrequencyEnvironment] = {}
    dataset_version = int(row["version_number"])
    for frequency in ("weekly", "monthly"):
        cohort_key = f"sp500_current_overlay_v{dataset_version}_{frequency}"
        with engine.connect() as connection:
            latest_cohort_version = connection.scalar(
                text(
                    "SELECT max(version_number) FROM "
                    "experiment.v022_evaluation_cohort_version "
                    "WHERE cohort_key=:key"
                ),
                {"key": cohort_key},
            )
        cohort_version = _cohort_publication_version(
            dataset_version,
            None if latest_cohort_version is None else int(latest_cohort_version),
        )
        cohort = cohort_service.publish(
            EvaluationCohortSpec(
                cohort_key=cohort_key,
                version_number=cohort_version,
                research_tier="rankable_research",
                frequency=frequency,
                universe_history_id=cast(uuid.UUID, row["universe_history_id"]),
                dataset_publication_id=dataset_publication_id,
                benchmark_dataset_publication_id=cast(
                    uuid.UUID, row["benchmark_dataset_publication_id"]
                ),
                security_market_quality_report_id=cast(
                    uuid.UUID, row["security_market_quality_report_id"]
                ),
                calendar_version_id=cast(uuid.UUID, row["calendar_version_id"]),
                warmup_start=row["warmup_start"],
                evaluation_start=row["evaluation_start"],
                evaluation_end=row["evaluation_end"],
                cost_bps_per_side=Decimal(str(row["cost_bps_per_side"])),
                created_by=created_by,
            )
        )
        runtime = runtime_service.publish(
            evaluation_cohort_version_id=cohort.evaluation_cohort_version_id,
            dataset_gate_assessment_id=dataset_gate_assessment_id,
            created_by=created_by,
        )
        result[frequency] = CurrentStockFrequencyEnvironment(cohort, runtime)
    return result
