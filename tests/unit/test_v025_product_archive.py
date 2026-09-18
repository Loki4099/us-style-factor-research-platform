import hashlib
from unittest.mock import Mock

import pytest

from style_rotation.product.archive import ProductArchiveError, ProductArchiveService


def fixture(tmp_path, monkeypatch):
    root = tmp_path / "products"
    (root / "fixture").mkdir(parents=True)
    (root / "fixture" / "manifest.json").write_bytes(b"evidence")
    data = {
        "product.product_definition": [{"product_key": "fixture", "product_definition_id": "d"}],
        "product.product_version": [
            {"product_version_id": "v", "product_definition_id": "d", "version_number": 1}
        ],
        "product.research_evidence": [
            {
                "product_research_evidence_id": "e",
                "product_version_id": "v",
                "manifest_uri": "fixture/manifest.json",
                "manifest_hash": hashlib.sha256(b"evidence").hexdigest(),
            }
        ],
        "product.recommendation": [],
    }
    store = ProductArchiveService(Mock(), product_root=root)
    monkeypatch.setattr(store, "metadata", lambda: data)
    return store, data


def test_archive_idempotent_verification_and_changed_product_guard(tmp_path, monkeypatch):
    store, data = fixture(tmp_path, monkeypatch)
    receipt = store.create()
    assert receipt.verified and receipt.product_keys == ("fixture",)
    assert store.create() == receipt
    store.require_unchanged_product(receipt.archive_id, "fixture")
    data["product.product_version"][0]["warning_codes"] = ["changed"]
    with pytest.raises(ProductArchiveError, match="changed_export_again"):
        store.require_unchanged_product(receipt.archive_id, "fixture")
    assert store.verify(receipt.archive_id) == receipt


def test_missing_persisted_evidence_prevents_archive(tmp_path, monkeypatch):
    store, _ = fixture(tmp_path, monkeypatch)
    (store.root / "fixture" / "manifest.json").unlink()
    with pytest.raises(ProductArchiveError, match="missing_or_corrupt"):
        store.create()
    assert not store.archives.exists()


def test_archive_rejects_escape(tmp_path, monkeypatch):
    store, _ = fixture(tmp_path, monkeypatch)
    with pytest.raises(ProductArchiveError, match="identity_invalid"):
        store.verify("../" + "a" * 64)
