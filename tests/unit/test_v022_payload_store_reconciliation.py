from __future__ import annotations

import hashlib
from pathlib import Path

from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.payload_store_reconciliation import (
    PayloadObjectRecord,
    reconcile_payload_stores,
)
from style_rotation.runtime.suite_runtime_planner import (
    processing_runtime_environment_fingerprint,
)


def _record(content: bytes, extension: str = "parquet") -> PayloadObjectRecord:
    content_hash = hashlib.sha256(content).hexdigest()
    return PayloadObjectRecord(
        content_hash=content_hash,
        storage_uri=f"payload-object://sha256/{content_hash}.{extension}",
        byte_size=len(content),
    )


def test_reconciliation_restores_only_exact_content_addressed_bytes(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    content = b"verified payload bytes"
    record = _record(content)
    LocalPayloadObjectStore(source_root).publish(content, file_extension="parquet")

    preview = reconcile_payload_stores([record], source_root=source_root, target_root=target_root)
    assert preview.recoverable_object_count == 1
    assert preview.restored_object_count == 0
    assert not preview.healthy

    restored = reconcile_payload_stores(
        [record], source_root=source_root, target_root=target_root, apply=True
    )
    assert restored.restored_object_count == 1
    assert restored.healthy
    assert LocalPayloadObjectStore(target_root).read(record.storage_uri) == content


def test_reconciliation_reports_unavailable_and_corrupt_objects(tmp_path: Path) -> None:
    missing = _record(b"missing")
    corrupt = _record(b"expected")
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    corrupt_path = source_root / "sha256" / f"{corrupt.content_hash}.parquet"
    corrupt_path.parent.mkdir(parents=True)
    corrupt_path.write_bytes(b"different")

    report = reconcile_payload_stores(
        [missing, corrupt], source_root=source_root, target_root=target_root
    )
    assert report.unavailable_hashes == (missing.content_hash,)
    assert report.corrupt_hashes == (corrupt.content_hash,)
    assert not report.healthy


def test_processing_environment_identity_includes_payload_root(tmp_path: Path) -> None:
    first = processing_runtime_environment_fingerprint(tmp_path / "first")
    replay = processing_runtime_environment_fingerprint(tmp_path / "first" / ".")
    second = processing_runtime_environment_fingerprint(tmp_path / "second")

    assert first == replay
    assert first != second
    assert len(first) == 64


def test_processing_environment_identity_has_no_global_damage_epoch(tmp_path: Path) -> None:
    first = processing_runtime_environment_fingerprint(tmp_path)
    replay = processing_runtime_environment_fingerprint(tmp_path / ".")

    assert first == replay
