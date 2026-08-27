from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.runtime_contract import V022RuntimeDataError


@dataclass(frozen=True, slots=True)
class PayloadAvailabilityIssue:
    payload_partition_id: uuid.UUID
    payload_object_id: uuid.UUID
    partition_key_hash: str
    content_hash: str
    storage_uri: str
    byte_size: int
    state: str
    observed_content_hash: str | None = None
    observed_byte_size: int | None = None


def verify_reusable_payload_manifest(
    engine: Engine,
    *,
    object_store: LocalPayloadObjectStore,
    payload_manifest_id: uuid.UUID,
) -> None:
    with engine.connect() as connection:
        rows = tuple(
            connection.execute(
                text(
                    """
                    SELECT partition.payload_partition_id,
                           partition.partition_key->>'partition_key_hash' AS partition_key_hash,
                           object.payload_object_id,object.object_content_hash,
                           object.storage_uri,object.byte_size,object.object_state,
                           object.verification_status,object.verified_at
                      FROM data.payload_manifest_partition link
                      JOIN data.payload_partition partition
                        ON partition.payload_partition_id=link.payload_partition_id
                      JOIN data.payload_object object
                        ON object.payload_object_id=partition.payload_object_id
                     WHERE link.payload_manifest_id=:manifest
                     ORDER BY link.ordinal
                    """
                ),
                {"manifest": payload_manifest_id},
            ).mappings()
        )
    if not rows:
        raise V022RuntimeDataError(
            "processing_reused_payload_manifest_empty",
            "Reusable Processing output has no Payload Object partitions",
            details={"payload_manifest_id": str(payload_manifest_id)},
        )

    issues: list[PayloadAvailabilityIssue] = []
    for row in rows:
        state = "present_verified"
        observed_hash: str | None = None
        observed_size: int | None = None
        if (
            row["object_state"] != "published"
            or row["verification_status"] != "verified"
            or row["verified_at"] is None
        ):
            state = "metadata_unavailable"
        else:
            try:
                actual_hash, actual_size = object_store.observe(str(row["storage_uri"]))
            except FileNotFoundError:
                state = "missing"
            except OSError:
                state = "unreadable"
            except ValueError:
                state = "corrupt"
            else:
                observed_hash = actual_hash
                observed_size = actual_size
                if actual_hash != str(row["object_content_hash"]) or actual_size != int(
                    row["byte_size"]
                ):
                    state = "corrupt"
        if state != "present_verified":
            issues.append(
                PayloadAvailabilityIssue(
                    row["payload_partition_id"],
                    row["payload_object_id"],
                    str(row["partition_key_hash"]),
                    str(row["object_content_hash"]),
                    str(row["storage_uri"]),
                    int(row["byte_size"]),
                    state,
                    observed_hash,
                    observed_size,
                )
            )

    if not issues:
        return

    with engine.begin() as connection:
        for issue in issues:
            invalidation_fingerprint = sha256_hexdigest(
                {
                    "payload_manifest_id": payload_manifest_id,
                    "payload_partition_id": issue.payload_partition_id,
                    "payload_object_id": issue.payload_object_id,
                    "failure_kind": issue.state,
                    "expected_content_hash": issue.content_hash,
                    "expected_byte_size": issue.byte_size,
                    "observed_content_hash": issue.observed_content_hash,
                    "observed_byte_size": issue.observed_byte_size,
                }
            )
            invalidation_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"bird:v0.23:payload-invalidation:{invalidation_fingerprint}",
            )
            connection.execute(
                text(
                    """
                    INSERT INTO ops.v023_payload_invalidation_event (
                      payload_invalidation_event_id,payload_manifest_id,
                      payload_partition_id,payload_object_id,partition_key_hash,
                      failure_kind,expected_content_hash,expected_byte_size,
                      observed_content_hash,observed_byte_size,invalidation_fingerprint
                    ) VALUES (
                      :id,:manifest,:partition,:object,:partition_key_hash,
                      :failure_kind,:expected_hash,:expected_size,
                      :observed_hash,:observed_size,:fingerprint
                    ) ON CONFLICT (invalidation_fingerprint) DO NOTHING
                    """
                ),
                {
                    "id": invalidation_id,
                    "manifest": payload_manifest_id,
                    "partition": issue.payload_partition_id,
                    "object": issue.payload_object_id,
                    "partition_key_hash": issue.partition_key_hash,
                    "failure_kind": issue.state,
                    "expected_hash": issue.content_hash,
                    "expected_size": issue.byte_size,
                    "observed_hash": issue.observed_content_hash,
                    "observed_size": issue.observed_byte_size,
                    "fingerprint": invalidation_fingerprint,
                },
            )
            if issue.state == "missing":
                connection.execute(
                    text(
                        """
                        UPDATE data.payload_object
                           SET object_state='deleted',last_marked_at=now()
                         WHERE payload_object_id=:object
                           AND object_state='published'
                        """
                    ),
                    {"object": issue.payload_object_id},
                )
            elif issue.state in {"unreadable", "corrupt"}:
                connection.execute(
                    text(
                        """
                        UPDATE data.payload_object
                           SET object_state='quarantined',verification_status='failed',
                               last_marked_at=now()
                         WHERE payload_object_id=:object
                           AND object_state='published'
                        """
                    ),
                    {"object": issue.payload_object_id},
                )

    first = issues[0]
    raise V022RuntimeDataError(
        "processing_reused_payload_object_unavailable",
        "Reusable Processing bytes are unavailable in the configured Payload namespace",
        details={
            "payload_manifest_id": str(payload_manifest_id),
            "unavailable_object_count": len(issues),
            "first_object_hash": first.content_hash,
            "first_object_state": first.state,
        },
    )
