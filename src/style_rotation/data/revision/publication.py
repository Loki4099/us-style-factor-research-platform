from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Literal

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.data.revision.contracts import DatasetRevisionManifest
from style_rotation.data.revision.quality import RevisionQualityReport
from style_rotation.lineage.service import ArtifactService, DependencyInput

ChannelKey = Literal[
    "logical_current", "research_consumable", "product_consumable", "export_consumable"
]


@dataclass(frozen=True, slots=True)
class DatasetRevisionPublication:
    dataset_revision_manifest_id: uuid.UUID
    artifact_id: uuid.UUID
    revision_fingerprint: str
    reused: bool


@dataclass(frozen=True, slots=True)
class DatasetChannelActivation:
    activation_id: uuid.UUID
    activation_artifact_id: uuid.UUID
    dataset_key: str
    channel_key: ChannelKey
    sequence_number: int
    dataset_revision_manifest_id: uuid.UUID
    reused: bool


class DatasetRevisionPublicationService:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        manifest: DatasetRevisionManifest,
        quality: RevisionQualityReport,
        refresh_run_id: uuid.UUID,
        dependencies: tuple[DependencyInput, ...] = (),
    ) -> DatasetRevisionPublication:
        if quality.revision_fingerprint != manifest.revision_fingerprint:
            raise ValueError("revision Quality Report does not bind this manifest")
        manifest_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.24:dataset-revision:{manifest.revision_fingerprint}",
        )
        content = {
            "manifest": manifest.model_dump(mode="json"),
            "quality": {
                **asdict(quality),
                "findings": [asdict(item) for item in quality.findings],
            },
        }
        publication = ArtifactService(self._engine).publish(
            artifact_type="v024_dataset_revision_manifest",
            artifact_key=(f"{manifest.dataset_key}:{manifest.revision_fingerprint[:16]}"),
            version_number=1,
            semantic_payload={
                "dataset_key": manifest.dataset_key,
                "domain": manifest.domain,
                "subject_identity": manifest.subject_identity,
                "time_axis": manifest.time_axis,
                "availability_axis": manifest.availability_axis,
                "revision_fingerprint": manifest.revision_fingerprint,
                "generation_fingerprint": manifest.generation_fingerprint,
            },
            content_payload=content,
            dependencies=dependencies,
            reason="publish immutable v0.24 Dataset revision",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                manifest_id=manifest_id,
                manifest=manifest,
                quality=quality,
                refresh_run_id=refresh_run_id,
            ),
        )
        return DatasetRevisionPublication(
            dataset_revision_manifest_id=manifest_id,
            artifact_id=publication.artifact_id,
            revision_fingerprint=manifest.revision_fingerprint,
            reused=publication.reused,
        )

    def activate(
        self,
        *,
        publication: DatasetRevisionPublication,
        dataset_key: str,
        channel_key: ChannelKey,
        expected_prior_manifest_id: uuid.UUID | None,
        reason: str,
        dataset_publication_id: uuid.UUID | None = None,
        gate_assessment_id: uuid.UUID | None = None,
    ) -> DatasetChannelActivation:
        if channel_key != "logical_current" and (
            dataset_publication_id is None or gate_assessment_id is None
        ):
            raise ValueError("consumer channel activation requires exact Dataset and Gate")
        with self._engine.connect() as connection:
            candidate = (
                connection.execute(
                    text(
                        "SELECT dataset_key,quality_status FROM "
                        "data.v023_dataset_revision_manifest WHERE "
                        "dataset_revision_manifest_id=:manifest"
                    ),
                    {"manifest": publication.dataset_revision_manifest_id},
                )
                .mappings()
                .one_or_none()
            )
            latest = (
                connection.execute(
                    text(
                        "SELECT sequence_number,dataset_revision_manifest_id FROM "
                        "data.v023_dataset_channel_activation WHERE dataset_key=:dataset AND "
                        "channel_key=:channel ORDER BY sequence_number DESC LIMIT 1"
                    ),
                    {"dataset": dataset_key, "channel": channel_key},
                )
                .mappings()
                .one_or_none()
            )
        if candidate is None or candidate["dataset_key"] != dataset_key:
            raise LookupError("Dataset channel candidate revision was not found")
        if channel_key != "logical_current" and candidate["quality_status"] != "passed":
            raise ValueError("consumer channel activation requires passed revision Quality")
        observed_prior = latest["dataset_revision_manifest_id"] if latest else None
        if observed_prior != expected_prior_manifest_id:
            raise ValueError("dataset channel compare-and-swap prior does not match")
        sequence = int(latest["sequence_number"]) + 1 if latest else 1
        activation_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            "bird:v0.24:dataset-channel-activation:"
            f"{dataset_key}:{channel_key}:{sequence}:{publication.revision_fingerprint}",
        )
        dependencies = [DependencyInput(publication.artifact_id, "dataset_revision", 0)]
        if dataset_publication_id is not None and gate_assessment_id is not None:
            with self._engine.connect() as connection:
                closure = (
                    connection.execute(
                        text(
                            "SELECT dataset.artifact_id AS dataset_artifact_id,"
                            "gate.artifact_id AS gate_artifact_id FROM "
                            "data.dataset_publication dataset JOIN "
                            "data.v022_dataset_gate_assessment gate ON "
                            "gate.dataset_publication_id=dataset.dataset_publication_id "
                            "WHERE dataset.dataset_publication_id=:dataset AND "
                            "gate.dataset_gate_assessment_id=:gate"
                        ),
                        {"dataset": dataset_publication_id, "gate": gate_assessment_id},
                    )
                    .mappings()
                    .one_or_none()
                )
            if closure is None:
                raise LookupError("consumer activation Dataset/Gate closure was not found")
            dependencies.extend(
                (
                    DependencyInput(closure["dataset_artifact_id"], "canonical_dataset", 1),
                    DependencyInput(closure["gate_artifact_id"], "dataset_gate", 2),
                )
            )
        artifact = ArtifactService(self._engine).publish(
            artifact_type="v023_dataset_channel_activation",
            artifact_key=f"{dataset_key}:{channel_key}",
            version_number=sequence,
            semantic_payload={
                "dataset_key": dataset_key,
                "channel_key": channel_key,
                "sequence_number": sequence,
                "prior_manifest_id": str(expected_prior_manifest_id),
                "manifest_id": str(publication.dataset_revision_manifest_id),
                "dataset_publication_id": str(dataset_publication_id),
                "gate_assessment_id": str(gate_assessment_id),
            },
            content_payload={"reason": reason},
            dependencies=tuple(dependencies),
            reason="activate v0.24 Dataset channel with compare-and-swap",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write_activation,
                activation_id=activation_id,
                dataset_key=dataset_key,
                channel_key=channel_key,
                sequence=sequence,
                expected_prior_manifest_id=expected_prior_manifest_id,
                manifest_id=publication.dataset_revision_manifest_id,
                dataset_publication_id=dataset_publication_id,
                gate_assessment_id=gate_assessment_id,
                reason=reason,
            ),
        )
        return DatasetChannelActivation(
            activation_id=activation_id,
            activation_artifact_id=artifact.artifact_id,
            dataset_key=dataset_key,
            channel_key=channel_key,
            sequence_number=sequence,
            dataset_revision_manifest_id=publication.dataset_revision_manifest_id,
            reused=artifact.reused,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        manifest_id: uuid.UUID,
        manifest: DatasetRevisionManifest,
        quality: RevisionQualityReport,
        refresh_run_id: uuid.UUID,
    ) -> None:
        parent_id = None
        if manifest.parent_revision_fingerprint is not None:
            parent_id = connection.scalar(
                text(
                    "SELECT dataset_revision_manifest_id FROM "
                    "data.v023_dataset_revision_manifest WHERE revision_fingerprint=:fingerprint"
                ),
                {"fingerprint": manifest.parent_revision_fingerprint},
            )
            if parent_id is None:
                raise LookupError("parent Dataset revision was not published")
        connection.execute(
            text(
                "INSERT INTO data.v023_dataset_revision_manifest ("
                "dataset_revision_manifest_id,artifact_id,data_refresh_run_id,dataset_key,"
                "parent_dataset_revision_manifest_id,revision_fingerprint,coverage_start,"
                "coverage_end,row_count,manifest_document,quality_status) VALUES ("
                ":id,:artifact,:run,:dataset,:parent,:fingerprint,:start,:end,:rows,"
                "CAST(:document AS jsonb),:quality)"
            ),
            {
                "id": manifest_id,
                "artifact": artifact_id,
                "run": refresh_run_id,
                "dataset": manifest.dataset_key,
                "parent": parent_id,
                "fingerprint": manifest.revision_fingerprint,
                "start": manifest.coverage_start,
                "end": manifest.coverage_end,
                "rows": manifest.row_count,
                "document": manifest.model_dump_json(),
                "quality": quality.status,
            },
        )
        for partition in manifest.partitions:
            connection.execute(
                text(
                    "INSERT INTO data.v023_dataset_revision_partition ("
                    "dataset_revision_partition_id,dataset_revision_manifest_id,partition_key,"
                    "asset_domain,calendar_year,asset_bucket,payload_hash,relative_path,row_count,"
                    "byte_count,coverage_start,coverage_end,source_identity_document) VALUES ("
                    ":id,:manifest,:key,:domain,:year,:bucket,:hash,:path,:rows,:bytes,:start,"
                    ":end,CAST(:sources AS jsonb))"
                ),
                {
                    "id": uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"bird:v0.24:revision-partition:{manifest.revision_fingerprint}:"
                        f"{partition.partition_key}",
                    ),
                    "manifest": manifest_id,
                    "key": partition.partition_key,
                    "domain": partition.domain,
                    "year": partition.year,
                    "bucket": partition.subject_bucket,
                    "hash": partition.payload_hash,
                    "path": partition.relative_object_path,
                    "rows": partition.row_count,
                    "bytes": partition.byte_count,
                    "start": partition.coverage_start,
                    "end": partition.coverage_end,
                    "sources": json.dumps(
                        {
                            "subject_identity": partition.subject_identity,
                            "subject_keys": partition.subject_keys,
                            "source_fingerprints_by_subject": (
                                partition.source_fingerprints_by_subject
                            ),
                        },
                        sort_keys=True,
                    ),
                },
            )
        connection.execute(
            text(
                "UPDATE ops.v023_data_refresh_run SET candidate_revision_manifest_id=:manifest "
                "WHERE data_refresh_run_id=:run"
            ),
            {"manifest": manifest_id, "run": refresh_run_id},
        )

    @staticmethod
    def _write_activation(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        activation_id: uuid.UUID,
        dataset_key: str,
        channel_key: ChannelKey,
        sequence: int,
        expected_prior_manifest_id: uuid.UUID | None,
        manifest_id: uuid.UUID,
        dataset_publication_id: uuid.UUID | None,
        gate_assessment_id: uuid.UUID | None,
        reason: str,
    ) -> None:
        latest = (
            connection.execute(
                text(
                    "SELECT sequence_number,dataset_revision_manifest_id FROM "
                    "data.v023_dataset_channel_activation WHERE dataset_key=:dataset AND "
                    "channel_key=:channel ORDER BY sequence_number DESC LIMIT 1 FOR UPDATE"
                ),
                {"dataset": dataset_key, "channel": channel_key},
            )
            .mappings()
            .one_or_none()
        )
        prior = latest["dataset_revision_manifest_id"] if latest else None
        observed_sequence = int(latest["sequence_number"]) if latest else 0
        if prior != expected_prior_manifest_id or sequence != observed_sequence + 1:
            raise ValueError("dataset channel activation lost compare-and-swap race")
        connection.execute(
            text(
                "INSERT INTO data.v023_dataset_channel_activation ("
                "dataset_channel_activation_id,dataset_key,channel_key,sequence_number,"
                "prior_dataset_revision_manifest_id,dataset_revision_manifest_id,"
                "dataset_publication_id,gate_assessment_id,activation_artifact_id,"
                "activated_at,reason) VALUES (:id,:dataset,:channel,:sequence,:prior,"
                ":manifest,:publication,:gate,:artifact,:at,:reason)"
            ),
            {
                "id": activation_id,
                "dataset": dataset_key,
                "channel": channel_key,
                "sequence": sequence,
                "prior": expected_prior_manifest_id,
                "manifest": manifest_id,
                "publication": dataset_publication_id,
                "gate": gate_assessment_id,
                "artifact": artifact_id,
                "at": datetime.now(UTC),
                "reason": reason,
            },
        )
