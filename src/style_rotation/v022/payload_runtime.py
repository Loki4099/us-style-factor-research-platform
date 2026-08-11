from __future__ import annotations

import hashlib
import io
import os
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pyarrow.parquet as pq  # type: ignore[import-untyped]
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v022.incremental_runtime import IncrementalRunPlan, PartitionWork


@dataclass(frozen=True, slots=True)
class ExecutedPartitionPayload:
    partition_key_hash: str
    content: bytes
    statistics: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PublishedNodeOutput:
    node_run_id: uuid.UUID
    payload_manifest_id: uuid.UUID
    manifest_artifact_id: uuid.UUID
    payload_partition_ids: tuple[uuid.UUID, ...]
    executed_partition_count: int
    reused_partition_count: int
    reused_publication: bool


@dataclass(frozen=True, slots=True)
class _StoredObject:
    content_hash: str
    storage_uri: str
    byte_size: int


@dataclass(frozen=True, slots=True)
class _PreparedPartition:
    work: PartitionWork
    payload_partition_id: uuid.UUID
    descriptor_hash: str
    payload_object_id: uuid.UUID | None
    stored_object: _StoredObject | None
    row_count: int
    statistics: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class _PublicationContext:
    node_run_id: uuid.UUID
    producer_artifact_id: uuid.UUID
    payload_contract_version_id: uuid.UUID
    physical_encoding_version_id: uuid.UUID
    output_port_key: str
    file_extension: str


class LocalPayloadObjectStore:
    """Filesystem backing for the content-addressed ``payload-object://`` namespace."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def publish(self, content: bytes, *, file_extension: str) -> _StoredObject:
        if not file_extension or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789._-"
            for character in file_extension
        ):
            raise ValueError("file_extension is not storage-safe")
        content_hash = hashlib.sha256(content).hexdigest()
        directory = self._root / "sha256"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{content_hash}.{file_extension}"
        if target.exists():
            existing = target.read_bytes()
            if hashlib.sha256(existing).hexdigest() != content_hash:
                raise ValueError(f"content-addressed object is corrupt: {target}")
        else:
            temporary_name: str | None = None
            try:
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
                    temporary_name = handle.name
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary_name, target)
                temporary_name = None
            finally:
                if temporary_name is not None:
                    Path(temporary_name).unlink(missing_ok=True)
        return _StoredObject(
            content_hash=content_hash,
            storage_uri=f"payload-object://sha256/{content_hash}.{file_extension}",
            byte_size=len(content),
        )


def publish_node_output(
    engine: Engine,
    *,
    object_store: LocalPayloadObjectStore,
    node_run_id: uuid.UUID,
    output_port_key: str,
    plan: IncrementalRunPlan,
    executed_payloads: tuple[ExecutedPartitionPayload, ...],
    encoding_key: str = "canonical_parquet",
    encoding_version: int = 1,
    retention_class: str = "cache",
) -> PublishedNodeOutput:
    """Publish one atomic Node Run output as a new immutable Payload Manifest."""

    if retention_class not in {"cache", "research", "product", "evidence", "export"}:
        raise ValueError("unsupported retention_class for Node output")
    payload_by_hash = _index_executed_payloads(executed_payloads)
    expected_execution = {
        item.partition_key_hash for item in plan.partitions if item.disposition == "execute"
    }
    if set(payload_by_hash) != expected_execution:
        raise ValueError("executed payloads must exactly match planned execute partitions")
    context = _load_publication_context(
        engine,
        node_run_id=node_run_id,
        output_port_key=output_port_key,
        encoding_key=encoding_key,
        encoding_version=encoding_version,
    )
    prepared = _prepare_partitions(
        engine,
        object_store=object_store,
        context=context,
        plan=plan,
        payload_by_hash=payload_by_hash,
    )
    dependencies = _publication_dependencies(engine, context, prepared)
    partition_identity = tuple(
        {
            "ordinal": ordinal,
            "partition_key_hash": item.work.partition_key_hash,
            "descriptor_hash": item.descriptor_hash,
            "payload_partition_id": item.payload_partition_id,
        }
        for ordinal, item in enumerate(prepared)
    )
    logical_fingerprint = sha256_hexdigest(
        {
            "payload_contract_version_id": context.payload_contract_version_id,
            "partitions": tuple(item.descriptor_hash for item in prepared),
        }
    )
    manifest_hash = sha256_hexdigest(
        {
            "node_run_id": node_run_id,
            "output_port_key": output_port_key,
            "physical_encoding_version_id": context.physical_encoding_version_id,
            "logical_payload_fingerprint": logical_fingerprint,
            "partitions": partition_identity,
        }
    )
    semantic_payload = {
        "node_run_id": node_run_id,
        "output_port_key": output_port_key,
        "payload_contract_version_id": context.payload_contract_version_id,
        "logical_payload_fingerprint": logical_fingerprint,
        "partition_descriptors": tuple(item.descriptor_hash for item in prepared),
    }
    content_payload = {
        **semantic_payload,
        "physical_encoding_version_id": context.physical_encoding_version_id,
        "manifest_hash": manifest_hash,
        "partitions": partition_identity,
    }
    publication = ArtifactService(engine).publish(
        artifact_type="v022_payload_manifest",
        artifact_key=f"node-output:{node_run_id}:{output_port_key}",
        version_number=1,
        semantic_payload=semantic_payload,
        content_payload=content_payload,
        dependencies=dependencies,
        reason=f"publish Node Run output {node_run_id}:{output_port_key}",
        draft_writer=partial(
            _write_manifest,
            context=context,
            prepared=prepared,
            logical_fingerprint=logical_fingerprint,
            manifest_hash=manifest_hash,
            retention_class=retention_class,
        ),
    )
    with engine.connect() as connection:
        manifest_id = connection.execute(
            text(
                "SELECT payload_manifest_id FROM data.payload_manifest "
                "WHERE artifact_id=:artifact_id"
            ),
            {"artifact_id": publication.artifact_id},
        ).scalar_one()
    return PublishedNodeOutput(
        node_run_id=node_run_id,
        payload_manifest_id=manifest_id,
        manifest_artifact_id=publication.artifact_id,
        payload_partition_ids=tuple(item.payload_partition_id for item in prepared),
        executed_partition_count=sum(item.work.disposition == "execute" for item in prepared),
        reused_partition_count=sum(item.work.disposition == "reuse" for item in prepared),
        reused_publication=publication.reused,
    )


def _load_publication_context(
    engine: Engine,
    *,
    node_run_id: uuid.UUID,
    output_port_key: str,
    encoding_key: str,
    encoding_version: int,
) -> _PublicationContext:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    """
                    SELECT run.status,run.artifact_id,artifact.status AS artifact_status,
                           port.payload_contract_version_id,
                           encoding.physical_encoding_version_id,encoding.file_extension,
                           (SELECT count(*) FROM processing.node_port candidate
                             WHERE candidate.node_version_id=run.node_version_id
                               AND candidate.direction='output') AS output_port_count
                    FROM processing.node_run run
                    JOIN lineage.artifact artifact ON artifact.artifact_id=run.artifact_id
                    JOIN processing.node_port port
                      ON port.node_version_id=run.node_version_id
                     AND port.direction='output' AND port.port_key=:output_port_key
                    JOIN data.physical_encoding_version encoding
                      ON encoding.encoding_key=:encoding_key
                     AND encoding.version_number=:encoding_version
                    WHERE run.node_run_id=:node_run_id
                    """
                ),
                {
                    "node_run_id": node_run_id,
                    "output_port_key": output_port_key,
                    "encoding_key": encoding_key,
                    "encoding_version": encoding_version,
                },
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise ValueError("unknown Node Run, output port, or encoding")
    if row["artifact_status"] != "published":
        raise ValueError("Node Run artifact must be published before its output")
    if row["status"] not in {"running", "completed"}:
        raise ValueError("Node Run output cannot be published from its current status")
    if row["output_port_count"] != 1:
        raise ValueError("multi-output Node publication requires an atomic output bundle")
    return _PublicationContext(
        node_run_id=node_run_id,
        producer_artifact_id=row["artifact_id"],
        payload_contract_version_id=row["payload_contract_version_id"],
        physical_encoding_version_id=row["physical_encoding_version_id"],
        output_port_key=output_port_key,
        file_extension=row["file_extension"],
    )


def _prepare_partitions(
    engine: Engine,
    *,
    object_store: LocalPayloadObjectStore,
    context: _PublicationContext,
    plan: IncrementalRunPlan,
    payload_by_hash: Mapping[str, ExecutedPartitionPayload],
) -> tuple[_PreparedPartition, ...]:
    result: list[_PreparedPartition] = []
    with engine.connect() as connection:
        for work in plan.partitions:
            if work.disposition == "reuse":
                if work.reused_payload_partition_id is None:
                    raise ValueError("reused work is missing payload_partition_id")
                partition_id = uuid.UUID(work.reused_payload_partition_id)
                row = (
                    connection.execute(
                        text(
                            """
                            SELECT partition_descriptor_hash,row_or_item_count,
                                   partition_key,coverage_document,statistics
                            FROM data.payload_partition
                            WHERE payload_partition_id=:partition_id
                            """
                        ),
                        {"partition_id": partition_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if row is None:
                    raise ValueError("planned reused Payload Partition does not exist")
                _validate_reused_partition(work, row["partition_key"], row["coverage_document"])
                result.append(
                    _PreparedPartition(
                        work=work,
                        payload_partition_id=partition_id,
                        descriptor_hash=row["partition_descriptor_hash"],
                        payload_object_id=None,
                        stored_object=None,
                        row_count=row["row_or_item_count"],
                        statistics=row["statistics"],
                    )
                )
                continue
            payload = payload_by_hash[work.partition_key_hash]
            row_count = _parquet_row_count(payload.content)
            stored = object_store.publish(payload.content, file_extension=context.file_extension)
            descriptor_hash = sha256_hexdigest(
                {
                    "object_content_hash": stored.content_hash,
                    "payload_contract_version_id": context.payload_contract_version_id,
                    "physical_encoding_version_id": context.physical_encoding_version_id,
                    "partition_key_hash": work.partition_key_hash,
                    "partition_key": dict(sorted(work.partition_key.items())),
                    "output_sessions": work.output_sessions,
                    "row_count": row_count,
                }
            )
            result.append(
                _PreparedPartition(
                    work=work,
                    payload_partition_id=uuid.uuid5(
                        uuid.NAMESPACE_URL, f"bird-v022:payload-partition:{descriptor_hash}"
                    ),
                    descriptor_hash=descriptor_hash,
                    payload_object_id=uuid.uuid5(
                        uuid.NAMESPACE_URL, f"bird-v022:payload-object:{stored.content_hash}"
                    ),
                    stored_object=stored,
                    row_count=row_count,
                    statistics=payload.statistics,
                )
            )
    return tuple(result)


def _publication_dependencies(
    engine: Engine,
    context: _PublicationContext,
    prepared: tuple[_PreparedPartition, ...],
) -> tuple[DependencyInput, ...]:
    source_artifacts: set[uuid.UUID] = set()
    reused_ids = [
        item.payload_partition_id for item in prepared if item.work.disposition == "reuse"
    ]
    if reused_ids:
        with engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        """
                    SELECT DISTINCT ON (link.payload_partition_id)
                           link.payload_partition_id,manifest.artifact_id
                    FROM data.payload_manifest_partition link
                    JOIN data.payload_manifest manifest
                      ON manifest.payload_manifest_id=link.payload_manifest_id
                    WHERE link.payload_partition_id = ANY(:partition_ids)
                    ORDER BY link.payload_partition_id,manifest.created_at,
                             manifest.payload_manifest_id
                    """
                    ),
                    {"partition_ids": reused_ids},
                )
                .mappings()
                .all()
            )
        source_by_partition = {row["payload_partition_id"]: row["artifact_id"] for row in rows}
        if set(source_by_partition) != set(reused_ids):
            raise ValueError("reused Payload Partition has no source Manifest")
        source_artifacts.update(source_by_partition.values())
    dependencies = [DependencyInput(context.producer_artifact_id, "producer_node_run", 0)]
    dependencies.extend(
        DependencyInput(artifact_id, "reused_payload_manifest", ordinal)
        for ordinal, artifact_id in enumerate(sorted(source_artifacts, key=str))
    )
    return tuple(dependencies)


def _write_manifest(
    connection: Connection,
    artifact_id: uuid.UUID,
    *,
    context: _PublicationContext,
    prepared: tuple[_PreparedPartition, ...],
    logical_fingerprint: str,
    manifest_hash: str,
    retention_class: str,
) -> None:
    persisted = (
        connection.execute(
            text(
                """
            SELECT partition_key_hash,status,source_revision_fingerprint
            FROM processing.node_run_partition
            WHERE node_run_id=:node_run_id
            """
            ),
            {"node_run_id": context.node_run_id},
        )
        .mappings()
        .all()
    )
    expected = {
        item.work.partition_key_hash: (
            "reused" if item.work.disposition == "reuse" else "planned",
            item.work.source_revision_fingerprint,
        )
        for item in prepared
    }
    actual = {
        row["partition_key_hash"]: (row["status"], row["source_revision_fingerprint"])
        for row in persisted
    }
    if actual != expected:
        raise ValueError("persisted Node Run partition plan does not match publication")
    for item in prepared:
        if item.stored_object is None or item.payload_object_id is None:
            continue
        connection.execute(
            text(
                """
                INSERT INTO data.payload_object (
                  payload_object_id,object_content_hash,storage_uri,byte_size,
                  object_state,verification_status,verified_at
                ) VALUES (
                  :object_id,:content_hash,:storage_uri,:byte_size,
                  'published','verified',:verified_at
                ) ON CONFLICT (object_content_hash) DO NOTHING
                """
            ),
            {
                "object_id": item.payload_object_id,
                "content_hash": item.stored_object.content_hash,
                "storage_uri": item.stored_object.storage_uri,
                "byte_size": item.stored_object.byte_size,
                "verified_at": datetime.now(UTC),
            },
        )
        object_row = (
            connection.execute(
                text(
                    "SELECT payload_object_id,storage_uri,byte_size FROM data.payload_object "
                    "WHERE object_content_hash=:content_hash"
                ),
                {"content_hash": item.stored_object.content_hash},
            )
            .mappings()
            .one()
        )
        if (
            object_row["payload_object_id"] != item.payload_object_id
            or object_row["storage_uri"] != item.stored_object.storage_uri
            or object_row["byte_size"] != item.stored_object.byte_size
        ):
            raise ValueError("content-addressed Payload Object identity conflict")
        connection.execute(
            text(
                """
                INSERT INTO data.payload_partition (
                  payload_partition_id,payload_object_id,partition_descriptor_hash,
                  byte_size,row_or_item_count,partition_key,coverage_document,statistics
                ) VALUES (
                  :partition_id,:object_id,:descriptor_hash,:byte_size,:row_count,
                  CAST(:partition_key AS jsonb),CAST(:coverage AS jsonb),
                  CAST(:statistics AS jsonb)
                ) ON CONFLICT (partition_descriptor_hash) DO NOTHING
                """
            ),
            {
                "partition_id": item.payload_partition_id,
                "object_id": item.payload_object_id,
                "descriptor_hash": item.descriptor_hash,
                "byte_size": item.stored_object.byte_size,
                "row_count": item.row_count,
                "partition_key": _json(
                    {
                        "fields": dict(sorted(item.work.partition_key.items())),
                        "partition_key_hash": item.work.partition_key_hash,
                    }
                ),
                "coverage": _json(_coverage(item.work)),
                "statistics": _json(dict(item.statistics)),
            },
        )
        partition_row = (
            connection.execute(
                text(
                    """
                SELECT payload_partition_id,payload_object_id,row_or_item_count,
                       partition_key,coverage_document,statistics
                FROM data.payload_partition
                WHERE partition_descriptor_hash=:descriptor_hash
                """
                ),
                {"descriptor_hash": item.descriptor_hash},
            )
            .mappings()
            .one()
        )
        expected_key = {
            "fields": dict(sorted(item.work.partition_key.items())),
            "partition_key_hash": item.work.partition_key_hash,
        }
        if (
            partition_row["payload_partition_id"] != item.payload_partition_id
            or partition_row["payload_object_id"] != item.payload_object_id
            or partition_row["row_or_item_count"] != item.row_count
            or partition_row["partition_key"] != expected_key
            or partition_row["coverage_document"] != _coverage(item.work)
            or partition_row["statistics"] != dict(item.statistics)
        ):
            raise ValueError("content-addressed Payload Partition identity conflict")
    manifest_id = uuid.uuid4()
    total_bytes = connection.execute(
        text(
            "SELECT coalesce(sum(byte_size),0) FROM data.payload_partition "
            "WHERE payload_partition_id = ANY(:partition_ids)"
        ),
        {"partition_ids": [item.payload_partition_id for item in prepared]},
    ).scalar_one()
    output_sessions = sorted(
        {session for item in prepared for session in item.work.output_sessions}
    )
    connection.execute(
        text(
            """
            INSERT INTO data.payload_manifest (
              payload_manifest_id,artifact_id,payload_contract_version_id,
              physical_encoding_version_id,producer_artifact_id,
              producer_output_port_key,logical_payload_fingerprint,manifest_hash,
              partition_count,byte_size,row_or_item_count,coverage_document,
              retention_class,materialization_state
            ) VALUES (
              :manifest_id,:artifact_id,:contract_id,:encoding_id,:producer_id,
              :output_port_key,:logical_fingerprint,:manifest_hash,
              :partition_count,:byte_size,:row_count,CAST(:coverage AS jsonb),
              :retention_class,'materialized'
            )
            """
        ),
        {
            "manifest_id": manifest_id,
            "artifact_id": artifact_id,
            "contract_id": context.payload_contract_version_id,
            "encoding_id": context.physical_encoding_version_id,
            "producer_id": context.producer_artifact_id,
            "output_port_key": context.output_port_key,
            "logical_fingerprint": logical_fingerprint,
            "manifest_hash": manifest_hash,
            "partition_count": len(prepared),
            "byte_size": total_bytes,
            "row_count": sum(item.row_count for item in prepared),
            "coverage": _json(
                {
                    "start": output_sessions[0].isoformat(),
                    "end": output_sessions[-1].isoformat(),
                    "session_count": len(output_sessions),
                }
            ),
            "retention_class": retention_class,
        },
    )
    for ordinal, item in enumerate(prepared):
        connection.execute(
            text(
                """
                INSERT INTO data.payload_manifest_partition (
                  payload_manifest_id,payload_partition_id,ordinal
                ) VALUES (:manifest_id,:partition_id,:ordinal)
                """
            ),
            {
                "manifest_id": manifest_id,
                "partition_id": item.payload_partition_id,
                "ordinal": ordinal,
            },
        )
        if item.work.disposition == "execute":
            connection.execute(
                text(
                    """
                    UPDATE processing.node_run_partition SET status='completed'
                    WHERE node_run_id=:node_run_id
                      AND partition_key_hash=:partition_key_hash AND status='planned'
                    """
                ),
                {
                    "node_run_id": context.node_run_id,
                    "partition_key_hash": item.work.partition_key_hash,
                },
            )
    connection.execute(
        text(
            """
            INSERT INTO processing.node_run_output (
              node_run_id,output_port_key,payload_manifest_id
            ) VALUES (:node_run_id,:output_port_key,:manifest_id)
            """
        ),
        {
            "node_run_id": context.node_run_id,
            "output_port_key": context.output_port_key,
            "manifest_id": manifest_id,
        },
    )
    connection.execute(
        text(
            """
            UPDATE processing.node_run
            SET status='completed',completed_at=:completed_at
            WHERE node_run_id=:node_run_id AND status='running'
            """
        ),
        {"node_run_id": context.node_run_id, "completed_at": datetime.now(UTC)},
    )


def _index_executed_payloads(
    payloads: tuple[ExecutedPartitionPayload, ...],
) -> dict[str, ExecutedPartitionPayload]:
    result: dict[str, ExecutedPartitionPayload] = {}
    for payload in payloads:
        if payload.partition_key_hash in result:
            raise ValueError("executed partition payload hashes must be unique")
        result[payload.partition_key_hash] = payload
    return result


def _parquet_row_count(content: bytes) -> int:
    try:
        metadata = pq.read_metadata(io.BytesIO(content))
    except Exception as error:
        raise ValueError("executed partition is not valid Parquet") from error
    return int(metadata.num_rows)


def _validate_reused_partition(
    work: PartitionWork, partition_key: object, coverage_document: object
) -> None:
    if not isinstance(partition_key, dict) or (
        partition_key.get("partition_key_hash") != work.partition_key_hash
    ):
        raise ValueError("reused Payload Partition key does not match planned work")
    if coverage_document != _coverage(work):
        raise ValueError("reused Payload Partition coverage does not match planned work")


def _coverage(work: PartitionWork) -> dict[str, object]:
    return {
        "start": work.output_sessions[0].isoformat(),
        "end": work.output_sessions[-1].isoformat(),
        "session_count": len(work.output_sessions),
    }


def _json(value: object) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
