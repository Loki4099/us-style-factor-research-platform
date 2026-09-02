from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import text

from style_rotation.config.settings import get_settings
from style_rotation.data.refresh.stock_current import StockCurrentRefreshRuntime
from style_rotation.data.revision.publication import (
    DatasetRevisionPublication,
    DatasetRevisionPublicationService,
)
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.current_stock_environment import (
    publish_current_stock_environment,
)


def main() -> int:
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            active = (
                connection.execute(
                    text(
                        """
                        SELECT activation.dataset_publication_id,
                               activation.gate_assessment_id,
                               activation.dataset_revision_manifest_id,
                               manifest.artifact_id AS manifest_artifact_id,
                               manifest.revision_fingerprint,
                               gate.universe_membership_ledger_id,
                               gate.assessed_coverage_end
                          FROM data.v023_dataset_channel_activation activation
                          JOIN data.v023_dataset_revision_manifest manifest
                            ON manifest.dataset_revision_manifest_id=
                               activation.dataset_revision_manifest_id
                          JOIN data.v022_dataset_gate_assessment gate
                            ON gate.dataset_gate_assessment_id=
                               activation.gate_assessment_id
                         WHERE activation.dataset_key=
                               'us_sp500_historical_daily_free_research_v1'
                           AND activation.channel_key='research_consumable'
                         ORDER BY activation.sequence_number DESC
                         LIMIT 1
                        """
                    )
                )
                .mappings()
                .one()
            )
            exclusions = (
                connection.execute(
                    text(
                        """
                        SELECT security_id,evidence_artifact_id
                          FROM data.v022_dataset_gate_uniform_exclusion
                         WHERE dataset_gate_assessment_id=:gate
                           AND reason_code='current_provider_unavailable'
                         ORDER BY ordinal
                        """
                    ),
                    {"gate": active["gate_assessment_id"]},
                )
                .mappings()
                .all()
            )
        if not exclusions:
            raise RuntimeError("Active stock overlay Gate has no provider exclusions to repair")
        evidence_ids = {item["evidence_artifact_id"] for item in exclusions}
        if len(evidence_ids) != 1:
            raise RuntimeError("Provider exclusions do not share one frozen evidence Artifact")
        runtime = StockCurrentRefreshRuntime(
            engine,
            artifact_root=Path(settings.v022_payload_directory),
            worker_key="stock-overlay-gate-repair",
        )
        successor_gate = runtime._publish_gate(
            dataset_id=active["dataset_publication_id"],
            ledger_id=active["universe_membership_ledger_id"],
            baseline=runtime._baseline(),
            target_session=active["assessed_coverage_end"],
            evidence_artifact=evidence_ids.pop(),
            failed=tuple(item["security_id"] for item in exclusions),
        )
        publication = DatasetRevisionPublication(
            dataset_revision_manifest_id=active["dataset_revision_manifest_id"],
            artifact_id=active["manifest_artifact_id"],
            revision_fingerprint=active["revision_fingerprint"],
            reused=True,
        )
        activation_service = DatasetRevisionPublicationService(engine)
        activations = {}
        for channel in ("research_consumable", "product_consumable", "export_consumable"):
            with engine.connect() as connection:
                prior = connection.scalar(
                    text(
                        """
                        SELECT dataset_revision_manifest_id
                          FROM data.v023_dataset_channel_activation
                         WHERE dataset_key=
                               'us_sp500_historical_daily_free_research_v1'
                           AND channel_key=:channel
                         ORDER BY sequence_number DESC
                         LIMIT 1
                        """
                    ),
                    {"channel": channel},
                )
            activation = activation_service.activate(
                publication=publication,
                dataset_key="us_sp500_historical_daily_free_research_v1",
                channel_key=channel,
                expected_prior_manifest_id=prior,
                reason="activate corrected current stock fallback Gate",
                dataset_publication_id=active["dataset_publication_id"],
                gate_assessment_id=successor_gate.dataset_gate_assessment_id,
            )
            activations[channel] = activation.sequence_number
        environments = publish_current_stock_environment(
            engine,
            dataset_publication_id=active["dataset_publication_id"],
            dataset_gate_assessment_id=successor_gate.dataset_gate_assessment_id,
            created_by="stock-overlay-gate-repair",
        )
        print(
            json.dumps(
                {
                    "dataset_gate_assessment_id": str(
                        successor_gate.dataset_gate_assessment_id
                    ),
                    "activations": activations,
                    "environments": {
                        frequency: {
                            "evaluation_cohort_version_id": str(
                                value.cohort.evaluation_cohort_version_id
                            ),
                            "evaluation_cohort_runtime_contract_id": str(
                                value.runtime.evaluation_cohort_runtime_contract_id
                            ),
                        }
                        for frequency, value in environments.items()
                    },
                },
                indent=2,
            )
        )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
