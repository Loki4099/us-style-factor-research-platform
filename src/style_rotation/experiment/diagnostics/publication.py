from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import Literal

import pandas as pd
from sqlalchemy import Engine, bindparam, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.diagnostics.calculations import (
    ProcessingEdgeDiagnostic,
    ProcessingNodeDiagnosticSummary,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput


@dataclass(frozen=True, slots=True)
class ProcessingDiagnosticContext:
    result_artifact_id: uuid.UUID
    construction_snapshot_id: uuid.UUID
    definition_id: str
    dataset_publication_id: uuid.UUID
    calculation_context_fingerprint: str
    evaluation_context_fingerprint: str
    frequency: Literal["weekly", "monthly"]
    target_artifact_id: uuid.UUID
    metric_engine_version: str
    coverage_start: date
    coverage_end: date
    requested_node_fingerprints: tuple[str, ...]
    completed_node_fingerprints: tuple[str, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


@dataclass(frozen=True, slots=True)
class PeriodicDiagnosticPayload:
    payload_hash: str
    relative_path: str
    row_count: int
    byte_count: int
    node_count: int


@dataclass(frozen=True, slots=True)
class ProcessingDiagnosticPublication:
    diagnostic_set_id: uuid.UUID
    artifact_id: uuid.UUID
    diagnostic_fingerprint: str
    availability: Literal["available", "partial"]
    periodic_payload: PeriodicDiagnosticPayload
    reused: bool


def write_periodic_diagnostic_payload(
    *, root: Path, context: ProcessingDiagnosticContext,
    summaries: tuple[ProcessingNodeDiagnosticSummary, ...]
) -> PeriodicDiagnosticPayload:
    rows = [
        {
            "semantic_node_fingerprint": summary.node_fingerprint,
            **asdict(period),
        }
        for summary in summaries
        for period in summary.periods
    ]
    frame = pd.DataFrame(rows)
    if frame.empty:
        frame = pd.DataFrame(
            columns=[
                "semantic_node_fingerprint",
                "decision_date",
                "expected_count",
                "observed_count",
                "coverage_ratio",
                "rank_ic",
                "rank_ic_reason_code",
                "top_bottom_return_spread",
                "activity_rate",
                "conditional_return",
            ]
        )
    frame = frame.sort_values(
        ["semantic_node_fingerprint", "decision_date"], kind="mergesort"
    )
    root.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".node-periods-", suffix=".parquet", dir=root)
    os.close(descriptor)
    temporary = Path(name)
    try:
        frame.to_parquet(temporary, index=False, compression="zstd")
        payload_hash = _file_sha256(temporary)
        target = root / payload_hash[:2] / f"{payload_hash}.parquet"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if _file_sha256(target) != payload_hash:
                raise ValueError("periodic diagnostic payload object is corrupt")
            temporary.unlink()
        else:
            os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return PeriodicDiagnosticPayload(
        payload_hash=payload_hash,
        relative_path=target.relative_to(root).as_posix(),
        row_count=len(frame),
        byte_count=target.stat().st_size,
        node_count=len(summaries),
    )


class ProcessingDiagnosticPublicationService:
    def __init__(self, engine: Engine, *, payload_root: Path) -> None:
        self._engine = engine
        self._payload_root = payload_root

    def publish(
        self,
        *,
        job_id: uuid.UUID,
        context: ProcessingDiagnosticContext,
        summaries: tuple[ProcessingNodeDiagnosticSummary, ...],
        edges: tuple[ProcessingEdgeDiagnostic, ...],
        bundle_ids: tuple[uuid.UUID, ...] = (),
    ) -> ProcessingDiagnosticPublication:
        if set(context.completed_node_fingerprints) != {
            item.node_fingerprint for item in summaries
        }:
            raise ValueError("diagnostic summaries do not match completed node set")
        payload = write_periodic_diagnostic_payload(
            root=self._payload_root, context=context, summaries=summaries
        )
        availability: Literal["available", "partial"] = (
            "available"
            if set(context.requested_node_fingerprints).issubset(
                context.completed_node_fingerprints
            )
            else "partial"
        )
        diagnostic_fingerprint = sha256_hexdigest(
            {
                "contract": "v0.23.processing_diagnostic_set.v1",
                "context": asdict(context),
                "summaries": tuple(asdict(item) for item in summaries),
                "edges": tuple(asdict(item) for item in edges),
                "periodic_payload_hash": payload.payload_hash,
                "bundle_ids": tuple(str(value) for value in bundle_ids),
            }
        )
        diagnostic_set_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:processing-diagnostic-set:{diagnostic_fingerprint}",
        )
        dependencies = self._dependencies(context, bundle_ids)
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_processing_diagnostic_set",
            artifact_key=(
                f"{context.result_artifact_id}:{context.definition_id}:"
                f"{diagnostic_fingerprint[:16]}"
            ),
            version_number=1,
            semantic_payload={
                "diagnostic_fingerprint": diagnostic_fingerprint,
                "context_fingerprint": context.fingerprint,
                "availability": availability,
            },
            content_payload={
                "summaries": [asdict(item) for item in summaries],
                "edges": [asdict(item) for item in edges],
                "periodic_payload": asdict(payload),
            },
            dependencies=dependencies,
            reason="publish immutable v0.23 processing-node diagnostics",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                diagnostic_set_id=diagnostic_set_id,
                job_id=job_id,
                context=context,
                diagnostic_fingerprint=diagnostic_fingerprint,
                availability=availability,
                periodic_payload=payload,
                summaries=summaries,
                edges=edges,
                bundle_ids=bundle_ids,
            ),
        )
        return ProcessingDiagnosticPublication(
            diagnostic_set_id=diagnostic_set_id,
            artifact_id=publication.artifact_id,
            diagnostic_fingerprint=diagnostic_fingerprint,
            availability=availability,
            periodic_payload=payload,
            reused=publication.reused,
        )

    def _dependencies(
        self,
        context: ProcessingDiagnosticContext,
        bundle_ids: tuple[uuid.UUID, ...],
    ) -> tuple[DependencyInput, ...]:
        with self._engine.connect() as connection:
            snapshot_artifact = connection.scalar(
                text(
                    "SELECT artifact_id FROM factor.v023_construction_snapshot WHERE "
                    "construction_snapshot_id=:id"
                ),
                {"id": context.construction_snapshot_id},
            )
            dataset_artifact = connection.scalar(
                text(
                    "SELECT artifact_id FROM data.dataset_publication WHERE "
                    "dataset_publication_id=:id"
                ),
                {"id": context.dataset_publication_id},
            )
            bundle_artifacts: tuple[uuid.UUID, ...] = ()
            if bundle_ids:
                statement = text(
                    "SELECT artifact_id FROM factor.v023_processing_node_bundle WHERE "
                    "processing_node_bundle_id IN :ids ORDER BY artifact_id"
                ).bindparams(bindparam("ids", expanding=True))
                bundle_artifacts = tuple(connection.scalars(statement, {"ids": bundle_ids}))
        if not isinstance(snapshot_artifact, uuid.UUID) or not isinstance(
            dataset_artifact, uuid.UUID
        ):
            raise LookupError("diagnostic context dependencies were not published")
        if len(bundle_artifacts) != len(bundle_ids):
            raise LookupError("diagnostic references an unknown NodeBundle")
        dependencies = [
            DependencyInput(context.result_artifact_id, "result", 0),
            DependencyInput(snapshot_artifact, "construction_snapshot", 0),
            DependencyInput(dataset_artifact, "dataset", 0),
            DependencyInput(context.target_artifact_id, "evaluation_target", 0),
        ]
        dependencies.extend(
            DependencyInput(artifact_id, "processing_node_bundle", ordinal)
            for ordinal, artifact_id in enumerate(bundle_artifacts)
        )
        return tuple(dependencies)

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        diagnostic_set_id: uuid.UUID,
        job_id: uuid.UUID,
        context: ProcessingDiagnosticContext,
        diagnostic_fingerprint: str,
        availability: Literal["available", "partial"],
        periodic_payload: PeriodicDiagnosticPayload,
        summaries: tuple[ProcessingNodeDiagnosticSummary, ...],
        edges: tuple[ProcessingEdgeDiagnostic, ...],
        bundle_ids: tuple[uuid.UUID, ...],
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO factor.v023_processing_diagnostic_set ("
                "processing_diagnostic_set_id,artifact_id,processing_diagnostic_job_id,"
                "result_artifact_id,construction_snapshot_id,definition_id,"
                "diagnostic_fingerprint,dataset_publication_id,"
                "calculation_context_fingerprint,evaluation_context_fingerprint,frequency,"
                "target_artifact_id,metric_engine_version,coverage_start,coverage_end,"
                "availability,periodic_payload_manifest) VALUES ("
                ":id,:artifact,:job,:result,:snapshot,:definition,:fingerprint,:dataset,"
                ":calculation,:evaluation,:frequency,:target,:engine,:start,:end,"
                ":availability,CAST(:periodic AS jsonb))"
            ),
            {
                "id": diagnostic_set_id,
                "artifact": artifact_id,
                "job": job_id,
                "result": context.result_artifact_id,
                "snapshot": context.construction_snapshot_id,
                "definition": context.definition_id,
                "fingerprint": diagnostic_fingerprint,
                "dataset": context.dataset_publication_id,
                "calculation": context.calculation_context_fingerprint,
                "evaluation": context.evaluation_context_fingerprint,
                "frequency": context.frequency,
                "target": context.target_artifact_id,
                "engine": context.metric_engine_version,
                "start": context.coverage_start,
                "end": context.coverage_end,
                "availability": availability,
                "periodic": json.dumps(asdict(periodic_payload)),
            },
        )
        for ordinal, bundle_id in enumerate(bundle_ids):
            connection.execute(
                text(
                    "INSERT INTO factor.v023_processing_diagnostic_bundle ("
                    "processing_diagnostic_set_id,processing_node_bundle_id,ordinal) "
                    "VALUES (:diagnostic,:bundle,:ordinal)"
                ),
                {"diagnostic": diagnostic_set_id, "bundle": bundle_id, "ordinal": ordinal},
            )
        for summary in summaries:
            connection.execute(
                text(
                    "INSERT INTO factor.v023_processing_node_diagnostic_summary ("
                    "processing_node_diagnostic_summary_id,processing_diagnostic_set_id,"
                    "semantic_node_fingerprint,metric_family,eligible,reason_code,"
                    "expected_count,observed_count,coverage_ratio,summary_document) VALUES ("
                    ":id,:diagnostic,:node,:family,:eligible,:reason,:expected,:observed,"
                    ":coverage,CAST(:document AS jsonb))"
                ),
                {
                    "id": uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"bird:v0.23:node-diagnostic:{diagnostic_fingerprint}:"
                        f"{summary.node_fingerprint}",
                    ),
                    "diagnostic": diagnostic_set_id,
                    "node": summary.node_fingerprint,
                    "family": summary.metric_family,
                    "eligible": summary.eligible,
                    "reason": summary.reason_code,
                    "expected": summary.expected_count,
                    "observed": summary.observed_count,
                    "coverage": summary.coverage_ratio,
                    "document": json.dumps(asdict(summary), default=str),
                },
            )
        for ordinal, edge in enumerate(edges):
            connection.execute(
                text(
                    "INSERT INTO factor.v023_processing_edge_diagnostic ("
                    "processing_edge_diagnostic_id,processing_diagnostic_set_id,"
                    "parent_fingerprint,child_fingerprint,ordinal,diagnostic_document) "
                    "VALUES (:id,:diagnostic,:parent,:child,:ordinal,CAST(:document AS jsonb))"
                ),
                {
                    "id": uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"bird:v0.23:edge-diagnostic:{diagnostic_fingerprint}:{ordinal}",
                    ),
                    "diagnostic": diagnostic_set_id,
                    "parent": edge.parent_fingerprint,
                    "child": edge.child_fingerprint,
                    "ordinal": ordinal,
                    "document": json.dumps(asdict(edge)),
                },
            )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
