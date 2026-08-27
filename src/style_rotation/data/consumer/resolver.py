from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy import Engine, text

ConsumerPurpose = Literal["research", "product", "export"]
ConsumerChannel = Literal[
    "research_consumable", "product_consumable", "export_consumable"
]

_CHANNEL_BY_PURPOSE: dict[ConsumerPurpose, ConsumerChannel] = {
    "research": "research_consumable",
    "product": "product_consumable",
    "export": "export_consumable",
}


@dataclass(frozen=True, slots=True)
class ResolvedDatasetConsumer:
    dataset_key: str
    purpose: ConsumerPurpose
    channel_key: ConsumerChannel
    activation_id: uuid.UUID
    activation_artifact_id: uuid.UUID
    sequence_number: int
    dataset_revision_manifest_id: uuid.UUID
    revision_fingerprint: str
    dataset_publication_id: uuid.UUID
    dataset_artifact_id: uuid.UUID
    gate_assessment_id: uuid.UUID
    gate_artifact_id: uuid.UUID
    coverage_start: date
    coverage_end: date
    activated_at: datetime
    quality_status: str
    product_eligibility: str


class DatasetConsumerResolver:
    """Resolve and immediately pin one exact gated Dataset channel head.

    Logical-current revisions are deliberately excluded: consumers require a
    materialized canonical Dataset and its exact passing Gate.  Passing an
    activation id provides stable replay; omitting it resolves the latest head.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def resolve(
        self,
        *,
        dataset_key: str,
        purpose: ConsumerPurpose,
        activation_id: uuid.UUID | None = None,
    ) -> ResolvedDatasetConsumer:
        channel = _CHANNEL_BY_PURPOSE[purpose]
        pin_predicate = (
            "AND activation.dataset_channel_activation_id=:activation_id"
            if activation_id is not None
            else ""
        )
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    f"""
                    SELECT activation.dataset_channel_activation_id,
                           activation.activation_artifact_id,
                           activation.sequence_number,activation.dataset_key,
                           activation.channel_key,activation.dataset_revision_manifest_id,
                           activation.dataset_publication_id,
                           activation.gate_assessment_id,activation.activated_at,
                           revision.revision_fingerprint,revision.coverage_start,
                           revision.coverage_end,revision.quality_status,
                           dataset.artifact_id AS dataset_artifact_id,
                           gate.artifact_id AS gate_artifact_id,
                           gate.product_eligibility,
                           activation_artifact.status AS activation_status,
                           revision_artifact.status AS revision_status,
                           dataset_artifact.status AS dataset_status,
                           gate_artifact.status AS gate_status
                      FROM data.v023_dataset_channel_activation activation
                      JOIN data.v023_dataset_revision_manifest revision
                        ON revision.dataset_revision_manifest_id=
                           activation.dataset_revision_manifest_id
                      JOIN lineage.artifact activation_artifact
                        ON activation_artifact.artifact_id=
                           activation.activation_artifact_id
                      JOIN lineage.artifact revision_artifact
                        ON revision_artifact.artifact_id=revision.artifact_id
                      JOIN data.dataset_publication dataset
                        ON dataset.dataset_publication_id=activation.dataset_publication_id
                      JOIN lineage.artifact dataset_artifact
                        ON dataset_artifact.artifact_id=dataset.artifact_id
                      JOIN data.v022_dataset_gate_assessment gate
                        ON gate.dataset_gate_assessment_id=activation.gate_assessment_id
                       AND gate.dataset_publication_id=activation.dataset_publication_id
                      JOIN lineage.artifact gate_artifact
                        ON gate_artifact.artifact_id=gate.artifact_id
                     WHERE activation.dataset_key=:dataset_key
                       AND activation.channel_key=:channel_key
                       {pin_predicate}
                     ORDER BY activation.sequence_number DESC
                     LIMIT 1
                    """
                ),
                {
                    "dataset_key": dataset_key,
                    "channel_key": channel,
                    "activation_id": activation_id,
                },
            ).mappings().one_or_none()
        if row is None:
            raise LookupError(
                f"no exact {channel} Dataset activation for {dataset_key}"
            )
        unpublished = tuple(
            key
            for key in (
                "activation_status",
                "revision_status",
                "dataset_status",
                "gate_status",
            )
            if row[key] != "published"
        )
        if unpublished:
            raise ValueError(
                "Dataset consumer activation has unpublished closure: "
                + ", ".join(unpublished)
            )
        if row["quality_status"] not in {"passed", "warning"}:
            raise ValueError("Dataset consumer activation does not have usable quality")
        if purpose == "product" and row["product_eligibility"] == "ineligible":
            raise ValueError("Product Dataset activation is ineligible")
        return ResolvedDatasetConsumer(
            dataset_key=str(row["dataset_key"]),
            purpose=purpose,
            channel_key=channel,
            activation_id=row["dataset_channel_activation_id"],
            activation_artifact_id=row["activation_artifact_id"],
            sequence_number=int(row["sequence_number"]),
            dataset_revision_manifest_id=row["dataset_revision_manifest_id"],
            revision_fingerprint=str(row["revision_fingerprint"]),
            dataset_publication_id=row["dataset_publication_id"],
            dataset_artifact_id=row["dataset_artifact_id"],
            gate_assessment_id=row["gate_assessment_id"],
            gate_artifact_id=row["gate_artifact_id"],
            coverage_start=row["coverage_start"],
            coverage_end=row["coverage_end"],
            activated_at=row["activated_at"],
            quality_status=str(row["quality_status"]),
            product_eligibility=str(row["product_eligibility"]),
        )


def consumer_channel(purpose: ConsumerPurpose) -> ConsumerChannel:
    return _CHANNEL_BY_PURPOSE[purpose]
