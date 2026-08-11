from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from style_rotation.v022.payload_runtime import LocalPayloadObjectStore


def test_local_object_store_uses_raw_content_hash_and_is_idempotent(tmp_path: Path) -> None:
    content = b"immutable parquet fixture"
    expected_hash = hashlib.sha256(content).hexdigest()
    store = LocalPayloadObjectStore(tmp_path)

    first = store.publish(content, file_extension="parquet")
    second = store.publish(content, file_extension="parquet")

    assert first == second
    assert first.content_hash == expected_hash
    assert first.storage_uri == f"payload-object://sha256/{expected_hash}.parquet"
    assert (tmp_path / "sha256" / f"{expected_hash}.parquet").read_bytes() == content


def test_local_object_store_rejects_corrupt_existing_content(tmp_path: Path) -> None:
    content = b"expected"
    store = LocalPayloadObjectStore(tmp_path)
    result = store.publish(content, file_extension="parquet")
    path = tmp_path / "sha256" / f"{result.content_hash}.parquet"
    path.write_bytes(b"corrupt")

    with pytest.raises(ValueError, match="corrupt"):
        store.publish(content, file_extension="parquet")
