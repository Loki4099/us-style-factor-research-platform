from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import Engine, text

from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore

_OBJECT_URI = re.compile(r"payload-object://sha256/([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,19})")


@dataclass(frozen=True, slots=True)
class PayloadObjectRecord:
    content_hash: str
    storage_uri: str
    byte_size: int


@dataclass(frozen=True, slots=True)
class PayloadStoreReconciliation:
    referenced_object_count: int
    present_object_count: int
    recoverable_object_count: int
    restored_object_count: int
    unavailable_hashes: tuple[str, ...]
    corrupt_hashes: tuple[str, ...]

    @property
    def healthy(self) -> bool:
        return (
            not self.unavailable_hashes
            and not self.corrupt_hashes
            and self.recoverable_object_count == self.restored_object_count
        )

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "healthy": self.healthy}


def published_payload_objects(engine: Engine) -> tuple[PayloadObjectRecord, ...]:
    """Return the current strong-root Payload Object closure."""

    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    """
                SELECT DISTINCT object.object_content_hash,object.storage_uri,
                                object.byte_size
                  FROM data.payload_manifest manifest
                  JOIN data.v022_strong_payload_manifest strong_root
                    ON strong_root.payload_manifest_id=manifest.payload_manifest_id
                  JOIN lineage.artifact artifact
                    ON artifact.artifact_id=manifest.artifact_id
                   AND artifact.status='published'
                  JOIN data.payload_manifest_partition link
                    ON link.payload_manifest_id=manifest.payload_manifest_id
                  JOIN data.payload_partition partition
                    ON partition.payload_partition_id=link.payload_partition_id
                  JOIN data.payload_object object
                    ON object.payload_object_id=partition.payload_object_id
                 WHERE manifest.materialization_state='materialized'
                   AND object.object_state='published'
                   AND object.verification_status='verified'
                   AND object.verified_at IS NOT NULL
                 ORDER BY object.object_content_hash
                """
                )
            )
            .mappings()
            .all()
        )
    return tuple(
        PayloadObjectRecord(
            content_hash=str(row["object_content_hash"]),
            storage_uri=str(row["storage_uri"]),
            byte_size=int(row["byte_size"]),
        )
        for row in rows
    )


def reconcile_payload_stores(
    records: Iterable[PayloadObjectRecord | Mapping[str, object]],
    *,
    source_root: Path,
    target_root: Path,
    apply: bool = False,
) -> PayloadStoreReconciliation:
    """Audit one target root and optionally restore exact bytes from another root.

    No database identity is changed.  A file is copied only when its source bytes
    reproduce both the content-addressed URI and the database byte size.
    """

    source = LocalPayloadObjectStore(source_root)
    target = LocalPayloadObjectStore(target_root)
    normalized = tuple(_record(item) for item in records)
    present = 0
    recoverable = 0
    restored = 0
    unavailable: list[str] = []
    corrupt: list[str] = []
    for record in normalized:
        if not _valid_record(record):
            corrupt.append(record.content_hash)
            continue
        target_state = _observe(target, record)
        if target_state == "present":
            present += 1
            continue
        if target_state == "corrupt":
            corrupt.append(record.content_hash)
            continue
        source_state = _observe(source, record)
        if source_state == "missing":
            unavailable.append(record.content_hash)
            continue
        if source_state == "corrupt":
            corrupt.append(record.content_hash)
            continue
        recoverable += 1
        if not apply:
            continue
        content = source.read(record.storage_uri)
        match = _OBJECT_URI.fullmatch(record.storage_uri)
        assert match is not None
        stored = target.publish(content, file_extension=match.group(2))
        if (
            stored.content_hash != record.content_hash
            or stored.storage_uri != record.storage_uri
            or stored.byte_size != record.byte_size
        ):
            raise RuntimeError("Restored Payload Object identity changed unexpectedly")
        restored += 1
    return PayloadStoreReconciliation(
        referenced_object_count=len(normalized),
        present_object_count=present,
        recoverable_object_count=recoverable,
        restored_object_count=restored,
        unavailable_hashes=tuple(unavailable),
        corrupt_hashes=tuple(corrupt),
    )


def _record(item: PayloadObjectRecord | Mapping[str, object]) -> PayloadObjectRecord:
    if isinstance(item, PayloadObjectRecord):
        return item
    byte_size = item["byte_size"]
    if isinstance(byte_size, bool) or not isinstance(byte_size, int):
        raise ValueError("Payload object byte_size must be an integer")
    return PayloadObjectRecord(
        content_hash=str(item["content_hash"]),
        storage_uri=str(item["storage_uri"]),
        byte_size=byte_size,
    )


def _valid_record(record: PayloadObjectRecord) -> bool:
    match = _OBJECT_URI.fullmatch(record.storage_uri)
    return bool(match and match.group(1) == record.content_hash and record.byte_size >= 0)


def _observe(store: LocalPayloadObjectStore, record: PayloadObjectRecord) -> str:
    try:
        content_hash, byte_size = store.observe(record.storage_uri)
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "corrupt"
    return (
        "present"
        if content_hash == record.content_hash and byte_size == record.byte_size
        else "corrupt"
    )
