import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from style_rotation.runtime import rolling_artifact as artifacts
from style_rotation.runtime.integrity import FileVerifier, confined


def fixture():
    metadata = dict(
        product_key="fixture",
        product_version_id="v1",
        input_fingerprint="a" * 64,
        computation_input_fingerprint="b" * 64,
        start="2025-01-01",
        end="2025-01-02",
    )
    provenance = {"fact": [{"source": "kept", "member": n} for n in range(100)]}
    paths = [
        dict(
            result_id=str(i),
            cost_profile=cost,
            provenance=provenance,
            metrics=[{"x": 1}],
            daily_path=[
                dict(session_date="2025-01-01", nav=1, unknown_status_held_sids="A"),
                dict(session_date="2025-01-02", nav=1.1, unknown_status_held_sids=None),
            ],
            holdings=[dict(session_date="2025-01-02", security_sid="A", weight=0.5)],
            trades=[dict(quantity=2)],
        )
        for i, cost in enumerate(("standard", "stress"))
    ]
    return metadata, provenance, paths


def test_split_result_roundtrips_and_warm_summary_never_reads_full_evidence(tmp_path, monkeypatch):
    metadata, provenance, paths = fixture()
    path, digest = artifacts.publish(tmp_path, metadata, paths, provenance)
    manifest = json.loads(path.read_bytes())
    assert manifest["schema"] == artifacts.SCHEMA and len(manifest["paths"]) == 2
    assert artifacts.read_complete(path, digest) == dict(metadata, paths=paths)
    expected = artifacts.read_summary(path, digest)
    common = confined(tmp_path, manifest["evidence"]["path"])
    blocked = {common, *[confined(tmp_path, r["path"]) for r in manifest["paths"]]}
    original = Path.open

    def guarded(self, *args, **kwargs):
        assert self.resolve() not in blocked, "warm reader opened full evidence"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    assert artifacts.read_summary(path, digest) == expected
    assert expected["paths"][0]["latest_holdings"] == paths[0]["holdings"]


def test_legacy_adapter_is_explicit_idempotent_and_preserves_old_bytes(tmp_path, monkeypatch):
    meta, common, paths = fixture()
    old = tmp_path / "old.json"
    payload = json.dumps(dict(meta, paths=paths)).encode()
    old.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    with pytest.raises(LookupError, match="not_prepared"):
        artifacts.read_summary(old, digest)
    assert artifacts.adapt_legacy(old, digest) == "prepared"
    assert old.read_bytes() == payload
    assert artifacts.adapt_legacy(old, digest) == "reused"
    original = Path.read_bytes

    def guarded(self):
        if self == old:
            pytest.fail("summary parsed old document")
        return original(self)

    # Large old files use stat to discriminate; small old roots may be inspected for schema.
    # The full legacy payload is never needed once is_manifest is known.
    monkeypatch.setattr(artifacts, "is_manifest", lambda p: False)
    monkeypatch.setattr(Path, "read_bytes", guarded)
    assert len(artifacts.read_summary(old, digest)["paths"]) == 2


def test_changed_or_missing_dependency_invalidates_warm_summary(tmp_path):
    meta, common, paths = fixture()
    path, digest = artifacts.publish(tmp_path, meta, paths, common)
    artifacts.read_summary(path, digest)
    manifest = json.loads(path.read_bytes())
    part = confined(tmp_path, manifest["evidence"]["path"])
    original = part.stat()
    payload = bytearray(part.read_bytes())
    payload[-2] ^= 1
    part.write_bytes(payload)
    os.utime(part, ns=(original.st_atime_ns, original.st_mtime_ns))
    with pytest.raises(ValueError, match="hash_differs"):
        artifacts.read_summary(path, digest)
    part.unlink()
    with pytest.raises(FileNotFoundError):
        artifacts.read_summary(path, digest)


def test_file_cache_audits_and_does_not_accept_changed_expected_hash(tmp_path):
    path = tmp_path / "v"
    path.write_bytes(b"abc")
    digest = hashlib.sha256(b"abc").hexdigest()
    cache = FileVerifier(maximum_entries=1, audit_seconds=3600)
    cache.verify(path, digest)
    cache.verify(path, digest)
    assert cache.hashed_bytes == 3 and cache.hits == 1
    cache.verify(path, digest, force=True)
    assert cache.hashed_bytes == 6
    with pytest.raises(ValueError, match="hash_differs"):
        cache.verify(path, "0" * 64)
    cache.audit_seconds = 0
    cache.verify(path, digest)
    assert cache.hashed_bytes == 12


def test_interrupted_publish_has_no_root_manifest_and_paths_are_confined(tmp_path, monkeypatch):
    meta, common, paths = fixture()
    original = artifacts.os.replace

    def interrupted(source, target):
        if Path(target).parent == tmp_path:
            raise OSError("interrupted")
        return original(source, target)

    monkeypatch.setattr(artifacts.os, "replace", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        artifacts.publish(tmp_path, meta, paths, common)
    assert not list(tmp_path.glob("*.json")) and not list(tmp_path.glob("*.tmp"))
    with pytest.raises(ValueError):
        confined(tmp_path, "../outside")


def test_ready_batch_reuses_full_verification_but_rechecks_file_identity(tmp_path, monkeypatch):
    from style_rotation.data import ready_market as ready
    from tests.unit.test_v030_ready_market import reference

    ref = reference()
    key = ready.key_for(ref)
    manifest = tmp_path / "ready-market/manifests" / ("c" * 64 + ".json")
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    obj = tmp_path / "ready-market/objects/part.parquet"
    obj.parent.mkdir()
    obj.write_bytes(b"abc")
    doc = dict(
        dataset_revision_id="00000000-0000-0000-0000-000000000001",
        revision_fingerprint="c" * 64,
        partitions=[dict(path="ready-market/objects/part.parquet", sha256="d" * 64, bytes=3)],
    )
    ready._atomic_json(ready._path(SimpleNamespace(data_root=tmp_path), key), doc)
    service = SimpleNamespace(
        data_root=tmp_path,
        engine=SimpleNamespace(
            connect=lambda: nullcontext(SimpleNamespace(execute=lambda *a, **k: []))
        ),
    )
    monkeypatch.setattr(ready, "ready_document", lambda *a, **k: doc)
    checks = []
    monkeypatch.setattr(ready, "verify_ready", lambda *a: checks.append(1))
    monkeypatch.setattr(
        "style_rotation.data.revision.contracts.load_dataset_revision_manifest",
        lambda *a: SimpleNamespace(
            partitions=[
                SimpleNamespace(
                    relative_object_path="part.parquet", payload_hash="d" * 64, byte_count=3
                )
            ]
        ),
    )
    assert ready.all_ready(service, (ref,))
    assert ready.all_ready(service, (ref,))
    assert len(checks) == 1
    obj.write_bytes(b"xyz")
    assert ready.all_ready(service, (ref,))
    assert len(checks) == 2


def test_http_summary_and_explicit_download_keep_version_binding(tmp_path, monkeypatch):
    from datetime import UTC, date, datetime
    from unittest.mock import Mock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from style_rotation.runtime.freshness import attach_freshness

    meta, common, paths = fixture()
    root = tmp_path / "rolling-backtests"
    path, digest = artifacts.publish(root, meta, paths, common)
    record = dict(
        object_path=str(path),
        content_hash=digest,
        product_version_id="v1",
        input_fingerprint=meta["input_fingerprint"],
        coverage_start=date(2025, 1, 1),
        coverage_end=date(2025, 1, 2),
        created_at=datetime.now(UTC),
    )
    connection = Mock()
    connection.execute.return_value.mappings.return_value.first.return_value = record
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    monkeypatch.setattr("style_rotation.runtime.freshness.AssetPoolService", lambda _: None)
    monkeypatch.setattr(
        "style_rotation.product.management.ProductManagementService",
        lambda *a, **k: SimpleNamespace(
            list=lambda: [
                SimpleNamespace(
                    product_key="fixture",
                    production_activation_channel="production_cn_etf_style9_plus_star1",
                )
            ]
        ),
    )
    monkeypatch.setattr(
        "style_rotation.runtime.freshness.expected_session", lambda _: date(2025, 1, 2)
    )
    monkeypatch.setattr(
        "style_rotation.runtime.freshness.rolling_inputs_current", lambda *a, **k: True
    )
    app = FastAPI()
    app.state.runtime_engine = engine
    app.state.runtime_output = tmp_path
    app.state.framework_sessions = SimpleNamespace(unified_inputs=True)
    attach_freshness(app)
    with TestClient(app) as client:
        summary = client.get("/api/v2/products/fixture/rolling-backtest")
        assert summary.status_code == 200 and summary.json()["market_current"]
        evidence = client.get("/api/v2/products/fixture/rolling-backtest/evidence")
        assert evidence.status_code == 200 and evidence.json()["paths"] == paths
        record["input_fingerprint"] = "different"
        assert client.get("/api/v2/products/fixture/rolling-backtest").status_code == 409
        assert client.get("/api/v2/products/fixture/rolling-backtest/evidence").status_code == 409
