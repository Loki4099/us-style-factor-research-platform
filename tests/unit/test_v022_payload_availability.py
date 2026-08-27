from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest

from style_rotation.runtime.payload_availability import verify_reusable_payload_manifest
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.runtime_contract import V022RuntimeDataError


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Result:
        return self

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.updates: list[dict[str, object]] = []

    def execute(self, statement: object, parameters: dict[str, object]) -> _Result:
        if "partition.payload_partition_id" in str(statement) and "SELECT" in str(statement):
            return _Result(self.rows)
        self.updates.append(parameters)
        return _Result([])


class _Context:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    def __enter__(self) -> _Connection:
        return self.connection

    def __exit__(self, *_args: object) -> None:
        return None


class _Engine:
    def __init__(self, connection: _Connection) -> None:
        self.connection = connection

    def connect(self) -> _Context:
        return _Context(self.connection)

    def begin(self) -> _Context:
        return _Context(self.connection)


def _row(content: bytes) -> dict[str, object]:
    content_hash = hashlib.sha256(content).hexdigest()
    return {
        "payload_partition_id": uuid.uuid4(),
        "partition_key_hash": "a" * 64,
        "payload_object_id": uuid.uuid4(),
        "object_content_hash": content_hash,
        "storage_uri": f"payload-object://sha256/{content_hash}.parquet",
        "byte_size": len(content),
        "object_state": "published",
        "verification_status": "verified",
        "verified_at": object(),
    }


def test_reusable_manifest_verifies_physical_bytes(tmp_path: Path) -> None:
    content = b"available payload"
    row = _row(content)
    LocalPayloadObjectStore(tmp_path).publish(content, file_extension="parquet")
    connection = _Connection([row])

    verify_reusable_payload_manifest(
        _Engine(connection),  # type: ignore[arg-type]
        object_store=LocalPayloadObjectStore(tmp_path),
        payload_manifest_id=uuid.uuid4(),
    )

    assert connection.updates == []


def test_reusable_manifest_marks_missing_bytes_deleted(tmp_path: Path) -> None:
    row = _row(b"missing payload")
    connection = _Connection([row])

    with pytest.raises(V022RuntimeDataError) as raised:
        verify_reusable_payload_manifest(
            _Engine(connection),  # type: ignore[arg-type]
            object_store=LocalPayloadObjectStore(tmp_path),
            payload_manifest_id=uuid.uuid4(),
        )

    assert raised.value.reason_code == "processing_reused_payload_object_unavailable"
    assert len(connection.updates) == 2
    assert connection.updates[0]["partition"] == row["payload_partition_id"]
    assert connection.updates[0]["partition_key_hash"] == "a" * 64
    assert connection.updates[1] == {"object": row["payload_object_id"]}
