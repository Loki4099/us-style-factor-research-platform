from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from style_rotation.config.contract_release import load_contract_release

ROOT = Path(__file__).resolve().parents[2]
RELEASE_ROOT = ROOT / "v0.24"
MANIFEST = RELEASE_ROOT / "contract_release.v0.24.0.json"


def _refresh_component_hash(manifest_path: Path, *, kind: str, path: Path) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    component = next(item for item in manifest["components"] if item["kind"] == kind)
    component["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_v024_release_is_the_only_byte_bound_five_component_contract() -> None:
    release = load_contract_release(MANIFEST)

    assert release.release_key == "MigratoryBird-v0.24"
    assert tuple(component.kind for component in release.components) == (
        "data_contracts",
        "assets",
        "factors",
        "research_methods",
        "products",
    )
    assert tuple(component.depends_on for component in release.components) == (
        (),
        ("data_contracts",),
        ("data_contracts", "assets"),
        ("data_contracts", "assets", "factors"),
        ("data_contracts", "assets", "factors", "research_methods"),
    )
    assert release.governance.legacy_identity_relabeling == "forbidden"
    assert release.governance.replacement_sequence == "build_validate_activate_delete"
    assert release.governance.product_contract == "canonical_v0.24_component"
    assert release.governance.cross_module_audit == "wp0.6_complete"
    assert release.governance.freeze_status == "frozen_for_implementation"
    assert release.governance.change_control == (
        "reopen_only_for_demonstrable_contract_error_then_revalidate_all_components"
    )


def test_v024_release_rejects_component_byte_drift(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    asset_path = copied / "registries" / "assets.v0.24.0.json"
    asset_path.write_bytes(asset_path.read_bytes() + b"\n")

    with pytest.raises(ValueError, match="hash differs"):
        load_contract_release(copied / MANIFEST.name)


def test_v024_release_rejects_unlisted_contract_json(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    (copied / "registries" / "shadow.json").write_text("{}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="unlisted or missing contract JSON"):
        load_contract_release(copied / MANIFEST.name)


def test_v024_release_rejects_unversioned_component_path(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    manifest_path = copied / MANIFEST.name
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    asset = next(item for item in manifest["components"] if item["kind"] == "assets")
    asset["path"] = "registries/assets.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="versioned canonical path"):
        load_contract_release(manifest_path)


def test_v024_release_rejects_component_version_mismatch(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    data_path = copied / "catalogs" / "data_contracts.v0.24.0.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    data["contract_version"] = "0.24.1"
    data_path.write_text(json.dumps(data), encoding="utf-8")

    manifest_path = copied / MANIFEST.name
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data_component = next(
        item for item in manifest["components"] if item["kind"] == "data_contracts"
    )
    data_component["sha256"] = hashlib.sha256(data_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="version differs from its release"):
        load_contract_release(manifest_path)


def test_v024_release_rejects_retired_contract_composition(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    factor_path = copied / "registries" / "factors.v0.24.0.json"
    factor = json.loads(factor_path.read_text(encoding="utf-8"))
    factor["overlays"] = []
    factor_path.write_text(json.dumps(factor), encoding="utf-8")

    manifest_path = copied / MANIFEST.name
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for component in manifest["components"]:
        if component["kind"] == "factors":
            component["sha256"] = hashlib.sha256(factor_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="retired mechanism"):
        load_contract_release(manifest_path)


def test_v024_release_rejects_unknown_factor_data_binding(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    factor_path = copied / "registries" / "factors.v0.24.0.json"
    factor = json.loads(factor_path.read_text(encoding="utf-8"))
    factor["input_contract"]["input_bindings"][0]["field_name"] = "unknown_field"
    factor_path.write_text(json.dumps(factor), encoding="utf-8")

    manifest_path = copied / MANIFEST.name
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    component = next(item for item in manifest["components"] if item["kind"] == "factors")
    component["sha256"] = hashlib.sha256(factor_path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="unknown governed data field"):
        load_contract_release(manifest_path)


def test_v024_release_validates_each_complete_component_schema(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    data_path = copied / "catalogs" / "data_contracts.v0.24.0.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    data["contract_scope_policy"]["shadow_authority"] = "retired"
    data_path.write_text(json.dumps(data), encoding="utf-8")
    manifest_path = copied / MANIFEST.name
    _refresh_component_hash(manifest_path, kind="data_contracts", path=data_path)

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        load_contract_release(manifest_path)


def test_v024_release_rejects_a_disconnected_factor_context_lane(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    data_path = copied / "catalogs" / "data_contracts.v0.24.0.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    signal = next(item for item in data["datasets"] if item["key"] == "signal_value_daily")
    signal["input_datasets"].remove("factor_context_value_daily")
    data_path.write_text(json.dumps(data), encoding="utf-8")
    manifest_path = copied / MANIFEST.name
    _refresh_component_hash(manifest_path, kind="data_contracts", path=data_path)

    with pytest.raises(ValueError, match="both canonical Factor outputs"):
        load_contract_release(manifest_path)


def test_v024_release_rejects_an_unreferenced_factor_operator(tmp_path: Path) -> None:
    copied = tmp_path / "v0.24"
    shutil.copytree(RELEASE_ROOT, copied)
    factor_path = copied / "registries" / "factors.v0.24.0.json"
    factors = json.loads(factor_path.read_text(encoding="utf-8"))
    unused = dict(factors["operator_registry"][0])
    unused["operator_key"] = "UnusedOperator"
    factors["operator_registry"].append(unused)
    factor_path.write_text(json.dumps(factors), encoding="utf-8")
    manifest_path = copied / MANIFEST.name
    _refresh_component_hash(manifest_path, kind="factors", path=factor_path)

    with pytest.raises(ValueError, match="unreferenced operator"):
        load_contract_release(manifest_path)
